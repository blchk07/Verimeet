import uuid
from datetime import datetime

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, NotFoundError
from app.core.storage import LocalFileStorage
from app.models.knowledge import MeetingMarker
from app.models.meeting import Meeting
from app.schemas.marker import MarkerCreate
from app.services import settings_service, timeline_service


def create_moment_marker(
    db: Session,
    meeting: Meeting,
    user_id: uuid.UUID,
    data: MarkerCreate,
) -> MeetingMarker:
    """Create a timestamped important moment bookmark idempotently (safe for IoT retries)."""
    normalized_label = data.label.strip() if data.label else None
    label_filter = (
        MeetingMarker.label == normalized_label
        if normalized_label is not None
        else MeetingMarker.label.is_(None)
    )
    existing = db.scalar(
        select(MeetingMarker).where(
            MeetingMarker.meeting_id == meeting.id,
            MeetingMarker.marker_type == "important_moment",
            MeetingMarker.event_time_utc == data.event_time_utc,
            label_filter,
        )
    )
    if existing is not None:
        return existing

    resolved_offset = timeline_service.resolve_marker_offset(
        db, meeting, data.event_time_utc, data.offset_sec
    )
    marker = MeetingMarker(
        meeting_id=meeting.id,
        created_by_id=user_id,
        marker_type="important_moment",
        event_time_utc=data.event_time_utc,
        offset_sec=resolved_offset,
        label=normalized_label,
    )
    try:
        db.add(marker)
        db.commit()
        db.refresh(marker)
        return marker
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def upload_whiteboard_photo(
    db: Session,
    meeting: Meeting,
    user_id: uuid.UUID,
    upload_file: UploadFile,
    storage: LocalFileStorage,
    *,
    event_time_utc: datetime,
    offset_sec: float | None = None,
    label: str | None = None,
    expected_sha256: str | None = None,
) -> MeetingMarker:
    """Persist a whiteboard photo anchored to meeting timeline with SHA-256 verification."""
    resolved_offset = timeline_service.resolve_marker_offset(
        db, meeting, event_time_utc, offset_sec
    )
    _, max_photo_bytes = settings_service.get_upload_limits(db)
    stored = storage.save_upload(
        f"photos/{meeting.id}",
        upload_file,
        expected_sha256=expected_sha256,
        max_bytes=max_photo_bytes,
    )
    marker = MeetingMarker(
        meeting_id=meeting.id,
        created_by_id=user_id,
        marker_type="whiteboard_photo",
        event_time_utc=event_time_utc,
        offset_sec=resolved_offset,
        label=label.strip() if label else None,
        photo_storage_key=stored.storage_key,
        photo_sha256=stored.sha256,
    )
    try:
        db.add(marker)
        db.commit()
        db.refresh(marker)
        return marker
    except SQLAlchemyError as exc:
        db.rollback()
        storage.delete_file(stored.storage_key)
        raise AppError("db_error", status_code=500) from exc


def list_markers(db: Session, meeting_id: uuid.UUID) -> list[MeetingMarker]:
    """List moments and whiteboard photos for a meeting ordered chronologically."""
    stmt = (
        select(MeetingMarker)
        .where(MeetingMarker.meeting_id == meeting_id)
        .order_by(MeetingMarker.offset_sec.asc(), MeetingMarker.created_at.asc())
    )
    return list(db.scalars(stmt))


def get_marker(db: Session, meeting_id: uuid.UUID, marker_id: uuid.UUID) -> MeetingMarker:
    """Fetch a marker belonging to the specified meeting."""
    marker = db.scalar(
        select(MeetingMarker).where(
            MeetingMarker.id == marker_id,
            MeetingMarker.meeting_id == meeting_id,
        )
    )
    if marker is None:
        raise NotFoundError("marker_not_found")
    return marker


def delete_marker(
    db: Session, marker: MeetingMarker, storage: LocalFileStorage
) -> None:
    """Remove marker record and associated whiteboard photo file if present."""
    photo_key = marker.photo_storage_key
    try:
        db.delete(marker)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    storage.delete_file(photo_key)
