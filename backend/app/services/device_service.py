import uuid

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from app.core.security import generate_device_token
from app.db.base import utcnow
from app.models.device import IoTDevice
from app.models.meeting import Meeting, RecordingConsent, RecordingPause
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.device import (
    DeviceHeartbeatRequest,
    DeviceSessionFinishRequest,
    DeviceSessionStartRequest,
    IoTDeviceCreate,
    IoTDeviceUpdate,
)
from app.services import timeline_service


def register_device(db: Session, owner: User, data: IoTDeviceCreate) -> tuple[IoTDevice, str]:
    """Register a new Raspberry Pi Zero 2 W device and generate a one-time token."""
    hw_id = data.hardware_id.strip()
    existing = db.scalar(select(IoTDevice).where(IoTDevice.hardware_id == hw_id))
    if existing is not None:
        raise ConflictError("device_exists")

    raw_token, token_hash = generate_device_token()
    device = IoTDevice(
        owner_id=owner.id,
        name=data.name.strip(),
        hardware_id=hw_id,
        token_hash=token_hash,
        firmware_version=data.firmware_version.strip(),
    )
    try:
        db.add(device)
        db.commit()
        db.refresh(device)
        return device, raw_token
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_devices(db: Session, user: User) -> list[IoTDevice]:
    """Return all devices for admin or devices owned by current user."""
    stmt = select(IoTDevice).order_by(IoTDevice.created_at.desc())
    if user.role != "admin":
        stmt = stmt.where(IoTDevice.owner_id == user.id)
    return list(db.scalars(stmt))


def get_device_checked(db: Session, device_id: uuid.UUID, user: User) -> IoTDevice:
    """Fetch device and verify caller is owner or administrator."""
    device = db.get(IoTDevice, device_id)
    if device is None:
        raise NotFoundError("not_found")
    if user.role != "admin" and device.owner_id != user.id:
        raise ForbiddenError("forbidden")
    return device


def update_device(
    db: Session, device: IoTDevice, data: IoTDeviceUpdate
) -> IoTDevice:
    """Update IoT device metadata or active status."""
    for field, value in data.model_dump(exclude_unset=True).items():
        if isinstance(value, str):
            value = value.strip()
        setattr(device, field, value)
    try:
        db.add(device)
        db.commit()
        db.refresh(device)
        return device
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def delete_device(db: Session, device: IoTDevice) -> None:
    """Delete an IoT device registration."""
    try:
        db.delete(device)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def rotate_device_token(
    db: Session, device: IoTDevice, actor_user: User
) -> tuple[IoTDevice, str]:
    """Rotate the authentication token of an IoT device and record an audit trail entry."""
    raw_token, token_hash = generate_device_token()
    device.token_hash = token_hash
    try:
        db.add(device)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                device_id=device.id,
                action="device.token_rotate",
                entity_type="iot_device",
                entity_id=device.id,
                details={"hardware_id": device.hardware_id},
            )
        )
        db.commit()
        db.refresh(device)
        return device, raw_token
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def record_heartbeat(
    db: Session, device: IoTDevice, data: DeviceHeartbeatRequest
) -> IoTDevice:
    """Update device telemetry: MicroSD free space, recording LED state, and last_seen_at."""
    device.storage_free_mb = data.storage_free_mb
    device.is_recording = data.is_recording
    if data.firmware_version is not None:
        device.firmware_version = data.firmware_version.strip()
    device.last_seen_at = utcnow()
    try:
        db.add(device)
        db.commit()
        db.refresh(device)
        return device
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def start_device_session(
    db: Session, device: IoTDevice, data: DeviceSessionStartRequest
) -> tuple[Meeting, RecordingConsent, bool]:
    """Idempotently create a meeting and explicit consent from an IoT recording session."""
    if not data.led_on:
        raise UnprocessableError("consent_led_required")

    existing = db.scalar(
        select(Meeting).where(
            Meeting.device_id == device.id,
            Meeting.local_session_id == data.local_session_id,
        )
    )
    if existing is not None:
        consent = db.scalar(
            select(RecordingConsent).where(RecordingConsent.meeting_id == existing.id)
        )
        if consent is None:
            raise AppError("db_error", status_code=500)
        return existing, consent, False

    meeting = Meeting(
        owner_id=device.owner_id,
        device_id=device.id,
        local_session_id=data.local_session_id,
        title=data.title.strip(),
        description=data.description,
        language=data.language,
        status="recording",
        started_at=data.started_at,
    )
    try:
        db.add(meeting)
        db.flush()

        consent = RecordingConsent(
            meeting_id=meeting.id,
            device_id=device.id,
            confirmed_by_id=device.owner_id,
            consent_method=data.consent_method,
            led_on=True,
            participants=data.participants,
            first_chunk_sha256=(
                data.first_chunk_sha256.lower() if data.first_chunk_sha256 else None
            ),
            consented_at=data.consented_at or data.started_at,
        )
        db.add(consent)
        db.add(
            AuditLog(
                device_id=device.id,
                user_id=device.owner_id,
                action="consent.device_session_start",
                entity_type="meeting",
                entity_id=meeting.id,
                details={
                    "local_session_id": data.local_session_id,
                    "consent_method": data.consent_method,
                    "led_on": True,
                },
            )
        )
        device.is_recording = True
        device.last_seen_at = utcnow()
        db.add(device)
        db.commit()
        db.refresh(meeting)
        db.refresh(consent)
        return meeting, consent, True
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def finish_device_session(
    db: Session,
    device: IoTDevice,
    meeting_id: uuid.UUID,
    data: DeviceSessionFinishRequest,
) -> Meeting:
    """Close an IoT recording session and persist pause intervals for timeline sync."""
    meeting = db.get(Meeting, meeting_id)
    if meeting is None:
        raise NotFoundError("meeting_not_found")
    if meeting.device_id != device.id:
        raise ForbiddenError("session_device_mismatch")

    try:
        meeting.ended_at = data.ended_at
        if meeting.status == "recording":
            meeting.status = "created"

        db.execute(delete(RecordingPause).where(RecordingPause.meeting_id == meeting.id))
        for pause in data.pauses:
            db.add(
                RecordingPause(
                    meeting_id=meeting.id,
                    paused_at=pause.paused_at,
                    resumed_at=pause.resumed_at,
                )
            )

        device.is_recording = False
        device.last_seen_at = utcnow()
        db.add(meeting)
        db.add(device)
        db.commit()
        db.refresh(meeting)
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    if data.pauses and meeting.started_at is not None:
        timeline_service.sync_meeting_markers(db, meeting)
    return meeting
