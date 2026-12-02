from __future__ import annotations

from collections import defaultdict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.i18n import (
    LOCALE_METADATA,
    format_datetime_local,
    format_distance_range,
    format_storage_bytes,
)
from app.models.knowledge import MeetingMarker, SummaryItem, Task, TranscriptSegment
from app.models.meeting import AudioFile, Meeting, RecordingPause
from app.models.user import User
from app.schemas.analytics import (
    LocalizedAnalyticsInfo,
    MeetingAnalyticsResponse,
    SpeakerStats,
    WorkspaceAnalyticsResponse,
)
from app.services import meeting_service


def _merged_speech_duration(intervals: list[tuple[float, float]]) -> float:
    """Merge overlapping [start_sec, end_sec] intervals to prevent double-counting."""
    if not intervals:
        return 0.0
    sorted_iv = sorted((max(0.0, s), max(s, e)) for s, e in intervals)
    total = 0.0
    cur_start, cur_end = sorted_iv[0]
    for s, e in sorted_iv[1:]:
        if s <= cur_end:
            cur_end = max(cur_end, e)
        else:
            total += cur_end - cur_start
            cur_start, cur_end = s, e
    total += cur_end - cur_start
    return round(total, 3)


def get_meeting_analytics(
    db: Session,
    meeting: Meeting,
    user: User,
    *,
    locale_override: str | None = None,
) -> MeetingAnalyticsResponse:
    """Compute objective statistical meeting metrics and localized display info (MF-8)."""
    audio_files = list(
        db.scalars(select(AudioFile).where(AudioFile.meeting_id == meeting.id))
    )
    pauses = list(
        db.scalars(select(RecordingPause).where(RecordingPause.meeting_id == meeting.id))
    )
    segments = list(
        db.scalars(select(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting.id))
    )
    summaries = list(
        db.scalars(select(SummaryItem).where(SummaryItem.meeting_id == meeting.id))
    )
    tasks = list(db.scalars(select(Task).where(Task.meeting_id == meeting.id)))
    markers = list(
        db.scalars(select(MeetingMarker).where(MeetingMarker.meeting_id == meeting.id))
    )

    total_pause_sec = round(
        sum(max(0.0, (p.resumed_at - p.paused_at).total_seconds()) for p in pauses),
        2,
    )
    audio_duration = sum(a.duration_sec for a in audio_files if a.duration_sec is not None)
    if audio_duration > 0:
        total_duration_sec = round(float(audio_duration), 2)
    elif meeting.started_at is not None and meeting.ended_at is not None:
        raw_wall = max(0.0, (meeting.ended_at - meeting.started_at).total_seconds())
        total_duration_sec = round(max(0.0, raw_wall - total_pause_sec), 2)
    elif segments:
        total_duration_sec = round(max(s.end_sec for s in segments), 2)
    else:
        total_duration_sec = 0.0

    active_speech_sec = _merged_speech_duration([(s.start_sec, s.end_sec) for s in segments])
    if total_duration_sec < active_speech_sec:
        total_duration_sec = round(active_speech_sec, 2)

    speech_ratio = (
        round(min(1.0, active_speech_sec / total_duration_sec), 4)
        if total_duration_sec > 0
        else 0.0
    )

    total_words = sum(len(s.text.split()) for s in segments)
    if active_speech_sec > 0:
        words_per_minute = round(total_words / (active_speech_sec / 60.0), 1)
    elif total_duration_sec > 0:
        words_per_minute = round(total_words / (total_duration_sec / 60.0), 1)
    else:
        words_per_minute = 0.0

    decisions_count = sum(1 for item in summaries if item.section_type == "decision")
    key_points_count = sum(1 for item in summaries if item.section_type == "key_point")
    open_questions_count = sum(1 for item in summaries if item.section_type == "open_question")

    duration_hours = total_duration_sec / 3600.0 if total_duration_sec > 0 else 0.0
    decisions_per_hour = round(decisions_count / duration_hours, 2) if duration_hours > 0 else 0.0

    tasks_total = len(tasks)
    tasks_pending = sum(1 for t in tasks if t.status == "pending_approval")
    tasks_approved = sum(1 for t in tasks if t.status == "approved")
    tasks_done = sum(1 for t in tasks if t.status == "done")
    approved_or_done = tasks_approved + tasks_done
    approved_tasks_per_hour = (
        round(approved_or_done / duration_hours, 2) if duration_hours > 0 else 0.0
    )
    task_approval_rate = round(approved_or_done / tasks_total, 4) if tasks_total > 0 else 0.0

    conf_vals = [s.confidence for s in segments if s.confidence is not None]
    avg_asr_confidence = (
        round(sum(conf_vals) / len(conf_vals), 3) if conf_vals else None
    )

    rms_vals = [a.avg_rms_energy for a in audio_files if a.avg_rms_energy is not None]
    avg_rms_energy = round(sum(rms_vals) / len(rms_vals), 6) if rms_vals else None

    important_moments_count = sum(
        1 for m in markers if m.marker_type == "important_moment"
    )
    whiteboard_photos_count = sum(
        1 for m in markers if m.marker_type == "whiteboard_photo"
    )

    speaker_map: dict[str, dict[str, float | int]] = defaultdict(
        lambda: {"segments": 0, "words": 0, "speech_sec": 0.0}
    )
    for seg in segments:
        label = seg.speaker_label or ("Невідомий мовець" if (locale_override or user.locale) == "uk" else "Unknown speaker")
        speaker_map[label]["segments"] += 1
        speaker_map[label]["words"] += len(seg.text.split())
        speaker_map[label]["speech_sec"] += max(0.0, seg.end_sec - seg.start_sec)

    total_speaker_sec = sum(float(v["speech_sec"]) for v in speaker_map.values())
    speaker_breakdown = [
        SpeakerStats(
            speaker_label=label,
            segments_count=int(stats["segments"]),
            words_count=int(stats["words"]),
            speech_sec=round(float(stats["speech_sec"]), 2),
            share_pct=round((float(stats["speech_sec"]) / total_speaker_sec) * 100.0, 1)
            if total_speaker_sec > 0
            else 0.0,
        )
        for label, stats in sorted(
            speaker_map.items(), key=lambda kv: -float(kv[1]["speech_sec"])
        )
    ]

    eff_locale = locale_override or user.locale
    meta = LOCALE_METADATA.get(eff_locale, LOCALE_METADATA["uk"])
    total_audio_bytes = sum(a.file_size_bytes for a in audio_files)
    localized = LocalizedAnalyticsInfo(
        locale=eff_locale,
        timezone=user.timezone,
        unit_system=user.unit_system,
        charset=meta["charset"],
        text_direction=meta["direction"],
        started_at_local=format_datetime_local(meeting.started_at, user.timezone, eff_locale),
        ended_at_local=format_datetime_local(meeting.ended_at, user.timezone, eff_locale),
        recommended_mic_range=format_distance_range(3.0, 4.0, user.unit_system, eff_locale),
        total_audio_size_formatted=format_storage_bytes(
            total_audio_bytes, user.unit_system, eff_locale
        ),
    )

    return MeetingAnalyticsResponse(
        meeting_id=meeting.id,
        title=meeting.title,
        status=meeting.status,
        total_duration_sec=total_duration_sec,
        active_speech_sec=active_speech_sec,
        speech_ratio=speech_ratio,
        total_words=total_words,
        words_per_minute=words_per_minute,
        decisions_count=decisions_count,
        key_points_count=key_points_count,
        open_questions_count=open_questions_count,
        decisions_per_hour=decisions_per_hour,
        tasks_total=tasks_total,
        tasks_pending=tasks_pending,
        tasks_approved=tasks_approved,
        tasks_done=tasks_done,
        approved_tasks_per_hour=approved_tasks_per_hour,
        task_approval_rate=task_approval_rate,
        avg_asr_confidence=avg_asr_confidence,
        avg_rms_energy=avg_rms_energy,
        pauses_count=len(pauses),
        total_pause_sec=total_pause_sec,
        important_moments_count=important_moments_count,
        whiteboard_photos_count=whiteboard_photos_count,
        speaker_breakdown=speaker_breakdown,
        localized=localized,
    )


def get_workspace_analytics(
    db: Session,
    user: User,
) -> WorkspaceAnalyticsResponse:
    """Aggregate meeting metrics across all meetings accessible to the current user."""
    meetings = meeting_service.list_accessible_meetings(db, user, limit=1000, offset=0)
    if not meetings:
        return WorkspaceAnalyticsResponse(
            total_meetings=0,
            processed_meetings=0,
            total_duration_hours=0.0,
            total_active_speech_hours=0.0,
            total_decisions=0,
            total_tasks=0,
            approved_or_done_tasks=0,
            overall_task_approval_rate=0.0,
            avg_words_per_minute=0.0,
        )

    per_meeting = [get_meeting_analytics(db, m, user) for m in meetings]
    processed = sum(1 for m in meetings if m.status == "processed")
    total_dur_sec = sum(a.total_duration_sec for a in per_meeting)
    total_active_sec = sum(a.active_speech_sec for a in per_meeting)
    total_decisions = sum(a.decisions_count for a in per_meeting)
    total_tasks = sum(a.tasks_total for a in per_meeting)
    approved_or_done = sum(a.tasks_approved + a.tasks_done for a in per_meeting)
    wpm_values = [a.words_per_minute for a in per_meeting if a.words_per_minute > 0]

    return WorkspaceAnalyticsResponse(
        total_meetings=len(meetings),
        processed_meetings=processed,
        total_duration_hours=round(total_dur_sec / 3600.0, 2),
        total_active_speech_hours=round(total_active_sec / 3600.0, 2),
        total_decisions=total_decisions,
        total_tasks=total_tasks,
        approved_or_done_tasks=approved_or_done,
        overall_task_approval_rate=round(approved_or_done / total_tasks, 4)
        if total_tasks > 0
        else 0.0,
        avg_words_per_minute=round(sum(wpm_values) / len(wpm_values), 1)
        if wpm_values
        else 0.0,
    )
