from __future__ import annotations

import logging

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ForbiddenError, UnprocessableError
from app.core.storage import LocalFileStorage
from app.models.knowledge import MeetingMarker, SummaryItem, Task, TranscriptSegment
from app.models.meeting import AudioFile, Meeting, RecordingConsent
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.knowledge import TranscriptSegmentIn
from app.schemas.processing import MeetingProcessRequest, MeetingProcessResponse
from app.services import (
    asr_service,
    audio_processing,
    embedding_service,
    knowledge_service,
    llm_service,
    priority_service,
    settings_service,
    timeline_service,
)

logger = logging.getLogger(__name__)


def process_meeting(
    db: Session,
    meeting: Meeting,
    storage: LocalFileStorage,
    actor_user: User,
    options: MeetingProcessRequest,
    *,
    asr_provider: asr_service.ASRProvider | None = None,
    llm_provider: llm_service.LLMProvider | None = None,
) -> MeetingProcessResponse:
    """Execute end-to-end meeting processing pipeline (MF-1..MF-7)."""
    audio_files = list(
        db.scalars(
            select(AudioFile)
            .where(AudioFile.meeting_id == meeting.id)
            .order_by(AudioFile.chunk_index.asc())
        )
    )
    existing_segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting.id)
            .order_by(TranscriptSegment.segment_index.asc(), TranscriptSegment.start_sec.asc())
        )
    )

    if audio_files:
        consent = db.scalar(
            select(RecordingConsent).where(RecordingConsent.meeting_id == meeting.id)
        )
        if consent is None or not consent.led_on:
            raise ForbiddenError("consent_required")
    elif not existing_segments:
        raise UnprocessableError("no_transcript_available")

    prev_status = meeting.status
    meeting.status = "transcribing"
    try:
        db.add(meeting)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    vad_chunks_analyzed = 0
    used_asr_name: str | None = None
    used_llm_name: str | None = None
    summary_created = 0
    tasks_created = 0
    markers_synced = 0

    try:
        # 1. MF-2: Run RMS/VAD metadata extraction on valid WAV chunks
        vad_threshold, vad_frame_ms = settings_service.get_vad_config(db)
        chunk_paths_with_dur: list[tuple] = []
        for audio in audio_files:
            path = storage.resolve_path(audio.storage_key)
            meta = audio_processing.try_extract_wav_metadata(
                path, base_threshold=vad_threshold, frame_ms=vad_frame_ms
            )
            if meta is not None:
                dur, sr, rms = meta
                audio.duration_sec = dur
                audio.sample_rate_hz = sr
                audio.avg_rms_energy = rms
                db.add(audio)
                vad_chunks_analyzed += 1
                chunk_paths_with_dur.append((path, dur))
            else:
                chunk_paths_with_dur.append((path, float(audio.duration_sec or 0.0)))
        if vad_chunks_analyzed > 0:
            db.commit()

        # 2. MF-3: Batch ASR transcription if requested and needed
        should_transcribe = (
            options.run_asr
            and bool(audio_files)
            and (options.overwrite_transcript or not existing_segments)
        )
        if should_transcribe:
            asr = asr_provider or asr_service.get_asr_provider()
            used_asr_name = asr.provider_name
            asr_segments = asr.transcribe_chunks(
                chunk_paths_with_dur, language=meeting.language
            )
            if asr_segments:
                batch = [
                    TranscriptSegmentIn(
                        segment_index=idx,
                        speaker_label=seg.speaker_label,
                        start_sec=seg.start_sec,
                        end_sec=seg.end_sec,
                        text=seg.text,
                        confidence=seg.confidence,
                    )
                    for idx, seg in enumerate(asr_segments)
                ]
                existing_segments = knowledge_service.replace_transcript_segments(
                    db, meeting, batch
                )

        if not existing_segments:
            meeting.status = prev_status
            db.add(meeting)
            db.commit()
            raise UnprocessableError("no_transcript_available")

        # 3. MF-6: Ensure 384-dim embeddings exist for all transcript segments
        if options.reindex_embeddings:
            embedding_service.index_meeting_segments(db, meeting.id)

        # 4. MF-7: Sync markers against pauses if started_at is set
        markers_synced = timeline_service.sync_meeting_markers(db, meeting)

        markers = list(
            db.scalars(
                select(MeetingMarker).where(MeetingMarker.meeting_id == meeting.id)
            )
        )
        seg_inputs = [
            llm_service.TranscriptInputSegment(
                start_sec=s.start_sec,
                end_sec=s.end_sec,
                text=s.text,
                speaker_label=s.speaker_label,
            )
            for s in existing_segments
        ]
        marker_inputs = [
            llm_service.MarkerInputItem(
                offset_sec=m.offset_sec,
                marker_type=m.marker_type,
                label=m.label,
            )
            for m in markers
        ]

        rag_cfg = settings_service.get_rag_config(db)
        temperature = float(rag_cfg["llm_temperature"])
        proximity_sec = float(rag_cfg["marker_proximity_sec"])
        audio_durations = [a.duration_sec for a in audio_files if a.duration_sec is not None]
        max_audio_dur = float(sum(audio_durations)) if audio_durations else None

        llm = llm_provider or llm_service.get_llm_provider()
        if options.generate_summary or options.extract_tasks:
            used_llm_name = llm.model_name

        # 5. MF-4: Grounded summary generation with strict interval verification
        if options.generate_summary:
            raw_summary = llm.generate_summary(
                seg_inputs,
                marker_inputs,
                language=meeting.language,
                temperature=temperature,
            )
            verified_summary = llm_service.validate_summary_grounding(
                raw_summary, seg_inputs, max_audio_dur
            )
            db.execute(delete(SummaryItem).where(SummaryItem.meeting_id == meeting.id))
            for item in verified_summary:
                db.add(
                    SummaryItem(
                        meeting_id=meeting.id,
                        section_type=item.section_type,
                        content=item.content,
                        start_sec=item.start_sec,
                        end_sec=item.end_sec,
                        model_name=item.model_name,
                    )
                )
            summary_created = len(verified_summary)

        # 6. MF-5: Task extraction & Formula (2.2) priority calculation
        if options.extract_tasks:
            db.execute(
                delete(Task).where(
                    Task.meeting_id == meeting.id,
                    Task.status == "pending_approval",
                    Task.assignee_id.is_(None),
                )
            )
            extracted_tasks = llm.extract_tasks(
                seg_inputs,
                marker_inputs,
                language=meeting.language,
                temperature=temperature,
            )
            weights = settings_service.get_priority_weights(db)
            for ext in extracted_tasks:
                has_marker = priority_service.has_nearby_important_marker(
                    db,
                    meeting.id,
                    ext.start_sec,
                    ext.end_sec,
                    proximity_sec=proximity_sec,
                )
                score = priority_service.calculate_task_priority(
                    semantic_importance=ext.semantic_importance,
                    due_date=None,
                    has_important_marker=has_marker,
                    weights=weights,
                ).priority_score
                db.add(
                    Task(
                        meeting_id=meeting.id,
                        title=ext.title,
                        description=ext.description,
                        source_quote=ext.source_quote,
                        start_sec=ext.start_sec,
                        end_sec=ext.end_sec,
                        status="pending_approval",
                        semantic_importance=ext.semantic_importance,
                        has_important_marker=has_marker,
                        priority_score=score,
                    )
                )
                tasks_created += 1

        meeting.status = "processed"
        db.add(meeting)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="meeting.process",
                entity_type="meeting",
                entity_id=meeting.id,
                details={
                    "vad_chunks": vad_chunks_analyzed,
                    "segments": len(existing_segments),
                    "summary_items": summary_created,
                    "tasks_created": tasks_created,
                    "asr_provider": used_asr_name,
                    "llm_model": used_llm_name,
                },
            )
        )
        db.commit()
    except AppError as exc:
        db.rollback()
        logger.warning(
            "Meeting %s processing failed with AppError(%s): %s",
            meeting.id,
            exc.message_key,
            exc.__cause__ or exc,
        )
        if exc.message_key != "no_transcript_available":
            try:
                meeting.status = "failed"
                db.add(meeting)
                db.commit()
            except SQLAlchemyError:
                db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Meeting %s processing failed unexpectedly", meeting.id)
        try:
            meeting.status = "failed"
            db.add(meeting)
            db.commit()
        except SQLAlchemyError:
            db.rollback()
        raise AppError("provider_error", status_code=500) from exc

    return MeetingProcessResponse(
        meeting_id=meeting.id,
        status=meeting.status,
        asr_provider=used_asr_name,
        llm_model=used_llm_name,
        vad_chunks_analyzed=vad_chunks_analyzed,
        transcript_segments_count=len(existing_segments),
        summary_items_created=summary_created,
        tasks_created=tasks_created,
        markers_synced=markers_synced,
    )
