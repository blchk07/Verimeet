import uuid

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    UnprocessableError,
)
from app.db.base import utcnow
from app.models.device import IoTDevice
from app.models.meeting import Meeting, RecordingConsent
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.consent import ConsentCreateRequest


def create_consent(
    db: Session,
    meeting: Meeting,
    data: ConsentCreateRequest,
    *,
    user: User | None = None,
    device: IoTDevice | None = None,
) -> RecordingConsent:
    """Record mandatory explicit consent with active LED confirmation before recording."""
    if not data.led_on:
        raise UnprocessableError("consent_led_required")

    existing = db.scalar(
        select(RecordingConsent).where(RecordingConsent.meeting_id == meeting.id)
    )
    if existing is not None:
        raise ConflictError("consent_already_exists")

    consent = RecordingConsent(
        meeting_id=meeting.id,
        device_id=device.id if device is not None else meeting.device_id,
        confirmed_by_id=user.id if user is not None else meeting.owner_id,
        consent_method=data.consent_method,
        led_on=True,
        participants=data.participants,
        first_chunk_sha256=(
            data.first_chunk_sha256.lower() if data.first_chunk_sha256 else None
        ),
        consented_at=data.consented_at or utcnow(),
    )
    try:
        db.add(consent)
        db.add(
            AuditLog(
                user_id=user.id if user is not None else None,
                device_id=device.id if device is not None else None,
                action="consent.create",
                entity_type="meeting",
                entity_id=meeting.id,
                details={"consent_method": data.consent_method, "led_on": True},
            )
        )
        db.commit()
        db.refresh(consent)
        return consent
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def get_consent(db: Session, meeting_id: uuid.UUID) -> RecordingConsent:
    """Return recorded consent for a meeting or raise 404."""
    consent = db.scalar(
        select(RecordingConsent).where(RecordingConsent.meeting_id == meeting_id)
    )
    if consent is None:
        raise NotFoundError("not_found")
    return consent
