import uuid
from typing import Any

from sqlalchemy import distinct, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from app.core.i18n import locale_sort_key
from app.models.device import IoTDevice
from app.models.knowledge import MeetingMarker
from app.models.meeting import AudioFile, Meeting, MeetingParticipant, RecordingPause
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.meeting import MeetingCreate, MeetingUpdate, ParticipantAddRequest


def get_meeting_checked(
    db: Session,
    meeting_id: uuid.UUID,
    user: User,
    *,
    require_edit: bool = False,
    require_owner: bool = False,
) -> Meeting:
    """Load meeting and enforce owner, admin, or participant access permissions."""
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise NotFoundError("meeting_not_found")

    if user.role == "admin" or meeting.owner_id == user.id:
        return meeting

    if require_owner:
        raise ForbiddenError("forbidden")

    participant = db.scalar(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.user_id == user.id,
        )
    )
    if participant is None:
        raise ForbiddenError("forbidden")
    if require_edit and participant.access_level != "editor":
        raise ForbiddenError("forbidden")
    return meeting


def get_meeting_for_actor(
    db: Session,
    meeting_id: uuid.UUID,
    user: User | None,
    device: IoTDevice | None,
    *,
    require_edit: bool = False,
) -> Meeting:
    """Resolve meeting and verify permissions for either an authenticated user or an IoT device."""
    if user is not None:
        return get_meeting_checked(db, meeting_id, user, require_edit=require_edit)

    if device is None:
        raise UnauthorizedError("invalid_device_token")
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise NotFoundError("meeting_not_found")
    if meeting.device_id == device.id:
        return meeting
    if meeting.device_id is None and meeting.owner_id == device.owner_id:
        return meeting
    raise ForbiddenError("session_device_mismatch")


def create_meeting(db: Session, owner: User, data: MeetingCreate) -> Meeting:
    """Create a new meeting owned by the authenticated user."""
    if data.device_id is not None:
        device = db.get(IoTDevice, data.device_id)
        if device is None:
            raise NotFoundError("not_found")
        if owner.role != "admin" and device.owner_id != owner.id:
            raise ForbiddenError("forbidden")

    meeting = Meeting(
        owner_id=owner.id,
        device_id=data.device_id,
        title=data.title.strip(),
        description=data.description,
        language=data.language,
        started_at=data.started_at,
    )
    try:
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        return meeting
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_accessible_meetings(
    db: Session,
    user: User,
    *,
    q: str | None = None,
    status_filter: str | None = None,
    sort_by: str = "created_desc",
    limit: int = 50,
    offset: int = 0,
) -> list[Meeting]:
    """List meetings the user owns or participates in (or all for admin)."""
    stmt = select(Meeting)
    if user.role != "admin":
        shared_ids = select(distinct(MeetingParticipant.meeting_id)).where(
            MeetingParticipant.user_id == user.id
        )
        stmt = stmt.where(
            or_(Meeting.owner_id == user.id, Meeting.id.in_(shared_ids))
        )

    if q:
        stmt = stmt.where(Meeting.title.ilike(f"%{q.strip()}%"))
    if status_filter:
        stmt = stmt.where(Meeting.status == status_filter)

    if sort_by in ("title_asc", "title_desc"):
        rows = list(db.scalars(stmt))
        rows.sort(
            key=lambda m: locale_sort_key(m.title, user.locale),
            reverse=(sort_by == "title_desc"),
        )
        return rows[offset : offset + limit]

    stmt = stmt.order_by(Meeting.created_at.desc()).limit(limit).offset(offset)
    return list(db.scalars(stmt))


def update_meeting(db: Session, meeting: Meeting, data: MeetingUpdate) -> Meeting:
    """Update editable meeting fields."""
    for field, value in data.model_dump(exclude_unset=True).items():
        if field == "title" and isinstance(value, str):
            value = value.strip()
        setattr(meeting, field, value)
    try:
        db.add(meeting)
        db.commit()
        db.refresh(meeting)
        return meeting
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def delete_meeting_gdpr(
    db: Session,
    meeting: Meeting,
    actor_user: User,
    storage: Any | None = None,
) -> None:
    """Permanently delete a meeting, cascade all child rows, log audit event, and remove files."""
    audio_keys = list(
        db.scalars(select(AudioFile.storage_key).where(AudioFile.meeting_id == meeting.id))
    )
    photo_keys = [
        key
        for key in db.scalars(
            select(MeetingMarker.photo_storage_key).where(
                MeetingMarker.meeting_id == meeting.id,
                MeetingMarker.photo_storage_key.is_not(None),
            )
        )
        if key
    ]
    all_keys = audio_keys + photo_keys
    meeting_id = meeting.id
    meeting_title = meeting.title

    try:
        db.delete(meeting)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="meeting.gdpr_delete",
                entity_type="meeting",
                entity_id=meeting_id,
                details={"title": meeting_title, "removed_files": len(all_keys)},
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    if storage is not None:
        for key in all_keys:
            storage.delete_file(key)


def add_participant(
    db: Session, meeting: Meeting, data: ParticipantAddRequest
) -> MeetingParticipant:
    """Grant a user editor or viewer access to a meeting."""
    if data.user_id == meeting.owner_id:
        raise ConflictError("owner_already_has_access")

    target_user = db.get(User, data.user_id)
    if target_user is None:
        raise NotFoundError("user_not_found")

    existing = db.scalar(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting.id,
            MeetingParticipant.user_id == data.user_id,
        )
    )
    if existing is not None:
        raise ConflictError("participant_exists")

    participant = MeetingParticipant(
        meeting_id=meeting.id,
        user_id=data.user_id,
        access_level=data.access_level,
    )
    try:
        db.add(participant)
        db.commit()
        db.refresh(participant)
        return participant
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_participants(db: Session, meeting_id: uuid.UUID) -> list[MeetingParticipant]:
    """List participants granted access to a meeting."""
    stmt = (
        select(MeetingParticipant)
        .where(MeetingParticipant.meeting_id == meeting_id)
        .order_by(MeetingParticipant.added_at.asc())
    )
    return list(db.scalars(stmt))


def remove_participant(db: Session, meeting_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Revoke participant access from a meeting."""
    participant = db.scalar(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.user_id == user_id,
        )
    )
    if participant is None:
        raise NotFoundError("not_found")
    try:
        db.delete(participant)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_meeting_pauses(db: Session, meeting_id: uuid.UUID) -> list[RecordingPause]:
    """List pause intervals recorded for a meeting ordered chronologically."""
    stmt = (
        select(RecordingPause)
        .where(RecordingPause.meeting_id == meeting_id)
        .order_by(RecordingPause.paused_at.asc())
    )
    return list(db.scalars(stmt))
