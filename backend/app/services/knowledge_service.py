import uuid

from sqlalchemy import delete, distinct, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, NotFoundError, UnprocessableError
from app.core.i18n import format_timecode
from app.models.knowledge import SummaryItem, TranscriptSegment
from app.models.meeting import AudioFile, Meeting, MeetingParticipant
from app.models.user import User
from app.schemas.knowledge import (
    SummaryItemIn,
    TranscriptSearchHit,
    TranscriptSegmentIn,
    TranscriptSegmentUpdate,
)
from app.services import embedding_service

TIME_TOLERANCE_SEC = 1.5


def replace_transcript_segments(
    db: Session, meeting: Meeting, segments: list[TranscriptSegmentIn]
) -> list[TranscriptSegment]:
    """Replace transcript segments for a meeting in a single atomic transaction."""
    try:
        db.execute(
            delete(TranscriptSegment).where(TranscriptSegment.meeting_id == meeting.id)
        )
        ordered = sorted(segments, key=lambda s: (s.segment_index, s.start_sec))
        embedder = embedding_service.get_embedding_provider()
        vectors = embedder.embed_texts([item.text.strip() for item in ordered])

        created: list[TranscriptSegment] = []
        for item, vec in zip(ordered, vectors):
            seg = TranscriptSegment(
                meeting_id=meeting.id,
                segment_index=item.segment_index,
                speaker_label=item.speaker_label,
                start_sec=item.start_sec,
                end_sec=item.end_sec,
                text=item.text.strip(),
                confidence=item.confidence,
                embedding=vec,
            )
            db.add(seg)
            created.append(seg)

        if meeting.status in ("created", "uploaded", "transcribing"):
            meeting.status = "processed"
            db.add(meeting)

        db.commit()
        for seg in created:
            db.refresh(seg)
        return created
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_transcript_segments(db: Session, meeting_id: uuid.UUID) -> list[TranscriptSegment]:
    """Return ordered transcript segments for a meeting."""
    stmt = (
        select(TranscriptSegment)
        .where(TranscriptSegment.meeting_id == meeting_id)
        .order_by(TranscriptSegment.segment_index.asc(), TranscriptSegment.start_sec.asc())
    )
    return list(db.scalars(stmt))


def edit_transcript_segment(
    db: Session,
    meeting_id: uuid.UUID,
    segment_id: uuid.UUID,
    data: TranscriptSegmentUpdate,
) -> TranscriptSegment:
    """Edit transcript text or speaker label and mark segment as manually edited (CN-3)."""
    segment = db.scalar(
        select(TranscriptSegment).where(
            TranscriptSegment.id == segment_id,
            TranscriptSegment.meeting_id == meeting_id,
        )
    )
    if segment is None:
        raise NotFoundError("not_found")

    updates = data.model_dump(exclude_unset=True)
    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(segment, field, value)
    if updates:
        segment.is_edited = True
        if "text" in updates:
            embedder = embedding_service.get_embedding_provider()
            segment.embedding = embedder.embed_texts([segment.text])[0]

    try:
        db.add(segment)
        db.commit()
        db.refresh(segment)
        return segment
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def search_transcripts(
    db: Session,
    user: User,
    query: str,
    *,
    limit: int = 20,
) -> list[TranscriptSearchHit]:
    """Full-text PostgreSQL search across transcripts of meetings accessible to the user."""
    cleaned = query.strip()
    if not cleaned:
        return []

    ts_query = func.plainto_tsquery("simple", cleaned)
    rank_expr = func.ts_rank(TranscriptSegment.search_vector, ts_query)

    stmt = (
        select(TranscriptSegment, Meeting.title, rank_expr.label("rank"))
        .join(Meeting, Meeting.id == TranscriptSegment.meeting_id)
        .where(TranscriptSegment.search_vector.op("@@")(ts_query))
    )
    if user.role != "admin":
        shared_ids = select(distinct(MeetingParticipant.meeting_id)).where(
            MeetingParticipant.user_id == user.id
        )
        stmt = stmt.where(
            or_(Meeting.owner_id == user.id, Meeting.id.in_(shared_ids))
        )

    stmt = stmt.order_by(rank_expr.desc(), TranscriptSegment.start_sec.asc()).limit(limit)
    rows = db.execute(stmt).all()
    return [
        TranscriptSearchHit(
            segment_id=seg.id,
            meeting_id=seg.meeting_id,
            meeting_title=meeting_title,
            speaker_label=seg.speaker_label,
            start_sec=seg.start_sec,
            end_sec=seg.end_sec,
            timecode=format_timecode(seg.start_sec),
            text=seg.text,
            rank=float(rank or 0.0),
        )
        for seg, meeting_title, rank in rows
    ]


def create_summary_items(
    db: Session, meeting_id: uuid.UUID, items: list[SummaryItemIn]
) -> list[SummaryItem]:
    """Store meeting summary items after validating time intervals against audio duration."""
    total_duration = db.scalar(
        select(func.sum(AudioFile.duration_sec)).where(
            AudioFile.meeting_id == meeting_id,
            AudioFile.duration_sec.is_not(None),
        )
    )
    if total_duration is not None:
        max_end = float(total_duration) + TIME_TOLERANCE_SEC
        for item in items:
            if item.end_sec > max_end:
                raise UnprocessableError("summary_out_of_range")

    created: list[SummaryItem] = []
    try:
        for item in items:
            entry = SummaryItem(
                meeting_id=meeting_id,
                section_type=item.section_type,
                content=item.content.strip(),
                start_sec=item.start_sec,
                end_sec=item.end_sec,
                model_name=item.model_name,
            )
            db.add(entry)
            created.append(entry)
        db.commit()
        for entry in created:
            db.refresh(entry)
        return created
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_summary_items(
    db: Session,
    meeting_id: uuid.UUID,
    *,
    section_type: str | None = None,
) -> list[SummaryItem]:
    """Return summary statements for a meeting ordered chronologically."""
    stmt = select(SummaryItem).where(SummaryItem.meeting_id == meeting_id)
    if section_type:
        stmt = stmt.where(SummaryItem.section_type == section_type)
    stmt = stmt.order_by(SummaryItem.start_sec.asc(), SummaryItem.created_at.asc())
    return list(db.scalars(stmt))
