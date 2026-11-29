import uuid

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    AppError,
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from app.core.i18n import format_timecode
from app.core.storage import LocalFileStorage
from app.models.meeting import AudioFile, Meeting, RecordingConsent
from app.models.system import SystemSetting
from app.schemas.audio import (
    AudioChunkVadResponse,
    MeetingAudioAnalysisResponse,
    SpeechIntervalOut,
)
from app.services.audio_processing import analyze_wav_vad, try_extract_wav_metadata


def _load_vad_params(db: Session) -> tuple[float, int]:
    row = db.get(SystemSetting, "vad_rms_threshold")
    if row and isinstance(row.value, dict):
        threshold = float(row.value.get("threshold", 0.02))
        frame_ms = int(row.value.get("frame_ms", 20))
        return threshold, frame_ms
    return 0.02, 20


def _load_max_audio_bytes(db: Session) -> int:
    row = db.get(SystemSetting, "upload_limits")
    if row and isinstance(row.value, dict) and "max_audio_mb" in row.value:
        return int(row.value["max_audio_mb"]) * 1024 * 1024
    return settings.max_audio_bytes


def upload_audio_file(
    db: Session,
    meeting: Meeting,
    upload_file: UploadFile,
    storage: LocalFileStorage,
    *,
    chunk_index: int = 0,
    duration_sec: float | None = None,
    sample_rate_hz: int | None = None,
    avg_rms_energy: float | None = None,
    expected_sha256: str | None = None,
) -> AudioFile:
    """Persist audio chunk after verifying explicit consent and SHA-256 checksum."""
    consent = db.scalar(
        select(RecordingConsent).where(RecordingConsent.meeting_id == meeting.id)
    )
    if consent is None or not consent.led_on:
        raise ForbiddenError("consent_required")

    existing_chunk = db.scalar(
        select(AudioFile).where(
            AudioFile.meeting_id == meeting.id,
            AudioFile.chunk_index == chunk_index,
        )
    )
    if existing_chunk is not None:
        raise ConflictError("audio_chunk_exists")

    normalized_expected = (
        expected_sha256.strip().lower()
        if expected_sha256 and expected_sha256.strip()
        else None
    )
    effective_expected_sha256 = normalized_expected
    if chunk_index == 0 and consent.first_chunk_sha256 is not None:
        consent_sha = consent.first_chunk_sha256.strip().lower()
        if normalized_expected is not None and normalized_expected != consent_sha:
            raise BadRequestError("checksum_mismatch")
        effective_expected_sha256 = consent_sha

    max_audio_bytes = _load_max_audio_bytes(db)
    stored = storage.save_upload(
        f"audio/{meeting.id}",
        upload_file,
        expected_sha256=effective_expected_sha256,
        max_bytes=max_audio_bytes,
    )

    if duration_sec is None or sample_rate_hz is None or avg_rms_energy is None:
        threshold, frame_ms = _load_vad_params(db)
        extracted = try_extract_wav_metadata(
            storage.resolve_path(stored.storage_key),
            base_threshold=threshold,
            frame_ms=frame_ms,
        )
        if extracted is not None:
            wav_duration, wav_sr, wav_rms = extracted
            if duration_sec is None:
                duration_sec = wav_duration
            if sample_rate_hz is None:
                sample_rate_hz = wav_sr
            if avg_rms_energy is None:
                avg_rms_energy = wav_rms

    audio = AudioFile(
        meeting_id=meeting.id,
        chunk_index=chunk_index,
        storage_key=stored.storage_key,
        original_filename=upload_file.filename or f"chunk_{chunk_index}.wav",
        mime_type=upload_file.content_type or "audio/wav",
        file_size_bytes=stored.size_bytes,
        sha256_checksum=stored.sha256,
        duration_sec=duration_sec,
        sample_rate_hz=sample_rate_hz,
        avg_rms_energy=avg_rms_energy,
    )
    try:
        db.add(audio)
        if chunk_index == 0 and consent.first_chunk_sha256 is None:
            consent.first_chunk_sha256 = stored.sha256
            db.add(consent)
        if meeting.status in ("created", "recording"):
            meeting.status = "uploaded"
            db.add(meeting)
        db.commit()
        db.refresh(audio)
        return audio
    except SQLAlchemyError as exc:
        db.rollback()
        storage.delete_file(stored.storage_key)
        raise AppError("db_error", status_code=500) from exc


def list_audio_files(db: Session, meeting_id: uuid.UUID) -> list[AudioFile]:
    """List uploaded audio chunks for a meeting ordered by chunk_index."""
    stmt = (
        select(AudioFile)
        .where(AudioFile.meeting_id == meeting_id)
        .order_by(AudioFile.chunk_index.asc())
    )
    return list(db.scalars(stmt))


def get_audio_file(db: Session, meeting_id: uuid.UUID, audio_id: uuid.UUID) -> AudioFile:
    """Fetch a specific audio file belonging to the given meeting."""
    audio = db.scalar(
        select(AudioFile).where(
            AudioFile.id == audio_id,
            AudioFile.meeting_id == meeting_id,
        )
    )
    if audio is None:
        raise NotFoundError("not_found")
    return audio


def analyze_meeting_audio(
    db: Session,
    meeting_id: uuid.UUID,
    storage: LocalFileStorage,
) -> MeetingAudioAnalysisResponse:
    """Run RMS Energy & adaptive VAD analysis across all WAV chunks of a meeting (MF-2)."""
    files = list_audio_files(db, meeting_id)
    if not files:
        raise UnprocessableError("no_audio_uploaded")

    threshold, frame_ms = _load_vad_params(db)
    chunk_results: list[AudioChunkVadResponse] = []
    cumulative_offset = 0.0
    total_duration = 0.0
    total_active = 0.0
    weighted_rms = 0.0
    weighted_snr = 0.0

    for audio in files:
        path = storage.resolve_path(audio.storage_key)
        vad = analyze_wav_vad(path, base_threshold=threshold, frame_ms=frame_ms)

        audio.duration_sec = vad.duration_sec
        audio.sample_rate_hz = vad.sample_rate_hz
        audio.avg_rms_energy = vad.avg_rms_energy
        db.add(audio)

        shifted_intervals = [
            SpeechIntervalOut(
                start_sec=round(cumulative_offset + item.start_sec, 3),
                end_sec=round(cumulative_offset + item.end_sec, 3),
                timecode=format_timecode(cumulative_offset + item.start_sec),
                avg_rms=item.avg_rms,
            )
            for item in vad.speech_intervals
        ]

        chunk_results.append(
            AudioChunkVadResponse(
                audio_id=audio.id,
                chunk_index=audio.chunk_index,
                duration_sec=vad.duration_sec,
                sample_rate_hz=vad.sample_rate_hz,
                channels=vad.channels,
                frame_ms=vad.frame_ms,
                total_frames=vad.total_frames,
                active_frames=vad.active_frames,
                avg_rms_energy=vad.avg_rms_energy,
                peak_rms_energy=vad.peak_rms_energy,
                noise_floor_rms=vad.noise_floor_rms,
                adaptive_threshold=vad.adaptive_threshold,
                active_speech_sec=vad.active_speech_sec,
                silence_sec=vad.silence_sec,
                speech_ratio=vad.speech_ratio,
                snr_db=vad.snr_db,
                quality_status=vad.quality_status,
                speech_intervals=shifted_intervals,
            )
        )

        cumulative_offset += vad.duration_sec
        total_duration += vad.duration_sec
        total_active += vad.active_speech_sec
        weighted_rms += vad.avg_rms_energy * vad.duration_sec
        weighted_snr += vad.snr_db * vad.duration_sec

    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    total_silence = round(max(0.0, total_duration - total_active), 3)
    speech_ratio = round(total_active / total_duration, 4) if total_duration > 0 else 0.0
    avg_rms = round(weighted_rms / total_duration, 6) if total_duration > 0 else 0.0
    avg_snr = round(weighted_snr / total_duration, 2) if total_duration > 0 else 0.0

    statuses = {c.quality_status for c in chunk_results}
    if statuses == {"silent"}:
        overall_status = "silent"
    elif "too_quiet" in statuses:
        overall_status = "too_quiet"
    elif "noisy" in statuses:
        overall_status = "noisy"
    else:
        overall_status = "good"

    return MeetingAudioAnalysisResponse(
        meeting_id=meeting_id,
        chunks_analyzed=len(chunk_results),
        total_duration_sec=round(total_duration, 3),
        active_speech_sec=round(total_active, 3),
        silence_sec=total_silence,
        speech_ratio=speech_ratio,
        avg_rms_energy=avg_rms,
        avg_snr_db=avg_snr,
        quality_status=overall_status,
        chunks=chunk_results,
    )
