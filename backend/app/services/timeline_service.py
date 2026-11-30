from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, UnprocessableError
from app.core.i18n import format_timecode
from app.models.knowledge import MeetingMarker, TranscriptSegment
from app.models.meeting import Meeting, RecordingPause
from app.schemas.marker import (
    MeetingTimelineResponse,
    TimelineMarkerEntry,
    TimelinePauseEntry,
    TimelineSegmentEntry,
)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def calculate_timeline_offset(
    event_time_utc: datetime,
    started_at: datetime,
    pauses: Sequence[tuple[datetime, datetime]],
) -> float:
    """Compute audio offset delta_t = (t_event - t_start) - sum(delta_t_pause) (MF-7, formula 2.4)."""
    t_event = _ensure_utc(event_time_utc)
    t_start = _ensure_utc(started_at)

    raw_elapsed = (t_event - t_start).total_seconds()
    if raw_elapsed <= 0.0:
        return 0.0

    total_pause_before_event = 0.0
    for paused_at, resumed_at in pauses:
        p_start = _ensure_utc(paused_at)
        p_end = _ensure_utc(resumed_at)
        if p_start >= t_event:
            continue
        effective_start = max(p_start, t_start)
        effective_end = min(p_end, t_event)
        if effective_end > effective_start:
            total_pause_before_event += (effective_end - effective_start).total_seconds()

    return round(max(0.0, raw_elapsed - total_pause_before_event), 2)


def resolve_marker_offset(
    db: Session,
    meeting: Meeting,
    event_time_utc: datetime,
    explicit_offset_sec: float | None,
) -> float:
    """Return explicit offset if supplied, otherwise compute pause-adjusted delta_t from started_at."""
    if explicit_offset_sec is not None:
        return round(max(0.0, float(explicit_offset_sec)), 2)

    if meeting.started_at is None:
        raise UnprocessableError("meeting_start_required")

    pauses = list(
        db.execute(
            select(RecordingPause.paused_at, RecordingPause.resumed_at)
            .where(RecordingPause.meeting_id == meeting.id)
            .order_by(RecordingPause.paused_at.asc())
        ).all()
    )
    return calculate_timeline_offset(
        event_time_utc,
        meeting.started_at,
        [(p[0], p[1]) for p in pauses],
    )


def sync_meeting_markers(db: Session, meeting: Meeting) -> int:
    """Recompute offset_sec for all markers of a meeting after pause intervals are updated."""
    if meeting.started_at is None:
        return 0

    pauses = [
        (row[0], row[1])
        for row in db.execute(
            select(RecordingPause.paused_at, RecordingPause.resumed_at)
            .where(RecordingPause.meeting_id == meeting.id)
            .order_by(RecordingPause.paused_at.asc())
        ).all()
    ]
    markers = list(
        db.scalars(select(MeetingMarker).where(MeetingMarker.meeting_id == meeting.id))
    )
    if not markers:
        return 0

    updated = 0
    for marker in markers:
        new_offset = calculate_timeline_offset(
            marker.event_time_utc, meeting.started_at, pauses
        )
        if marker.offset_sec != new_offset:
            marker.offset_sec = new_offset
            db.add(marker)
            updated += 1

    if updated > 0:
        try:
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise AppError("db_error", status_code=500) from exc

    return updated


def _match_segment_for_offset(
    offset_sec: float, segments: list[TranscriptSegment]
) -> TranscriptSegment | None:
    if not segments:
        return None
    for seg in segments:
        if seg.start_sec <= offset_sec <= seg.end_sec:
            return seg
    return min(
        segments,
        key=lambda seg: min(abs(offset_sec - seg.start_sec), abs(offset_sec - seg.end_sec)),
    )


def build_meeting_timeline(db: Session, meeting: Meeting) -> MeetingTimelineResponse:
    """Assemble chronological meeting timeline linking whiteboard photos and markers to transcript."""
    pauses = list(
        db.scalars(
            select(RecordingPause)
            .where(RecordingPause.meeting_id == meeting.id)
            .order_by(RecordingPause.paused_at.asc())
        )
    )
    markers = list(
        db.scalars(
            select(MeetingMarker)
            .where(MeetingMarker.meeting_id == meeting.id)
            .order_by(MeetingMarker.offset_sec.asc(), MeetingMarker.created_at.asc())
        )
    )
    segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting.id)
            .order_by(TranscriptSegment.segment_index.asc(), TranscriptSegment.start_sec.asc())
        )
    )

    pause_entries = [
        TimelinePauseEntry(
            id=p.id,
            paused_at=p.paused_at,
            resumed_at=p.resumed_at,
            duration_sec=round((p.resumed_at - p.paused_at).total_seconds(), 2),
        )
        for p in pauses
    ]
    total_pause_sec = round(sum(p.duration_sec for p in pause_entries), 2)

    marker_entries: list[TimelineMarkerEntry] = []
    for m in markers:
        matched = _match_segment_for_offset(m.offset_sec, segments)
        marker_entries.append(
            TimelineMarkerEntry(
                id=m.id,
                marker_type=m.marker_type,
                event_time_utc=m.event_time_utc,
                offset_sec=m.offset_sec,
                timecode=format_timecode(m.offset_sec),
                label=m.label,
                has_photo=m.photo_storage_key is not None,
                photo_sha256=m.photo_sha256,
                matched_segment_id=matched.id if matched else None,
                matched_segment_timecode=format_timecode(matched.start_sec) if matched else None,
                matched_speaker=matched.speaker_label if matched else None,
                matched_segment_text=matched.text if matched else None,
            )
        )

    segment_entries = [
        TimelineSegmentEntry(
            id=seg.id,
            segment_index=seg.segment_index,
            speaker_label=seg.speaker_label,
            start_sec=seg.start_sec,
            end_sec=seg.end_sec,
            timecode=format_timecode(seg.start_sec),
            text=seg.text,
        )
        for seg in segments
    ]

    return MeetingTimelineResponse(
        meeting_id=meeting.id,
        started_at=meeting.started_at,
        ended_at=meeting.ended_at,
        total_pause_sec=total_pause_sec,
        pauses=pause_entries,
        markers=marker_entries,
        segments=segment_entries,
    )
