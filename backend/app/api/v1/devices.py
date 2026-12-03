import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_device, get_current_user, require_roles
from app.db.session import get_db
from app.models.device import IoTDevice
from app.models.user import User
from app.schemas.device import (
    DeviceHeartbeatRequest,
    DeviceSessionFinishRequest,
    DeviceSessionFinishResponse,
    DeviceSessionResponse,
    DeviceSessionStartRequest,
    DeviceTokenRotateResponse,
    IoTDeviceCreate,
    IoTDeviceCreatedResponse,
    IoTDeviceResponse,
    IoTDeviceUpdate,
)
from app.services import device_service

user_devices_router = APIRouter(prefix="/devices", tags=["iot-devices"])
device_agent_router = APIRouter(prefix="/device", tags=["iot-device-agent"])


@user_devices_router.post(
    "", response_model=IoTDeviceCreatedResponse, status_code=status.HTTP_201_CREATED
)
def register_device(
    payload: IoTDeviceCreate,
    current_user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> IoTDeviceCreatedResponse:
    """Register a new Raspberry Pi Zero 2 W device and return its one-time token."""
    device, raw_token = device_service.register_device(db, current_user, payload)
    base = IoTDeviceResponse.model_validate(device)
    return IoTDeviceCreatedResponse(**base.model_dump(), device_token=raw_token)


@user_devices_router.get("", response_model=list[IoTDeviceResponse])
def list_devices(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[IoTDeviceResponse]:
    """List IoT devices belonging to the current user (or all for admin)."""
    devices = device_service.list_devices(db, current_user)
    return [IoTDeviceResponse.model_validate(d) for d in devices]


@user_devices_router.get("/{device_id}", response_model=IoTDeviceResponse)
def get_device(
    device_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IoTDeviceResponse:
    device = device_service.get_device_checked(db, device_id, current_user)
    return IoTDeviceResponse.model_validate(device)


@user_devices_router.patch("/{device_id}", response_model=IoTDeviceResponse)
def update_device(
    device_id: uuid.UUID,
    payload: IoTDeviceUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> IoTDeviceResponse:
    device = device_service.get_device_checked(db, device_id, current_user)
    updated = device_service.update_device(db, device, payload)
    return IoTDeviceResponse.model_validate(updated)


@user_devices_router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_device(
    device_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    device = device_service.get_device_checked(db, device_id, current_user)
    device_service.delete_device(db, device)


@user_devices_router.post("/{device_id}/rotate-token", response_model=DeviceTokenRotateResponse)
def rotate_device_token(
    device_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DeviceTokenRotateResponse:
    """Issue a new X-Device-Token for a Raspberry Pi Zero 2 W and invalidate the old one."""
    device = device_service.get_device_checked(db, device_id, current_user)
    updated, raw_token = device_service.rotate_device_token(db, device, current_user)
    return DeviceTokenRotateResponse(
        device_id=updated.id,
        hardware_id=updated.hardware_id,
        device_token=raw_token,
    )


@device_agent_router.post("/heartbeat", response_model=IoTDeviceResponse)
def device_heartbeat(
    payload: DeviceHeartbeatRequest,
    current_device: IoTDevice = Depends(get_current_device),
    db: Session = Depends(get_db),
) -> IoTDeviceResponse:
    """Update IoT device MicroSD free space and recording LED status."""
    updated = device_service.record_heartbeat(db, current_device, payload)
    return IoTDeviceResponse.model_validate(updated)


@device_agent_router.post("/sessions", response_model=DeviceSessionResponse)
def start_device_session(
    payload: DeviceSessionStartRequest,
    response: Response,
    current_device: IoTDevice = Depends(get_current_device),
    db: Session = Depends(get_db),
) -> DeviceSessionResponse:
    """Idempotently register an offline/live IoT recording session with mandatory consent."""
    meeting, consent, created = device_service.start_device_session(db, current_device, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return DeviceSessionResponse(
        meeting_id=meeting.id,
        consent_id=consent.id,
        local_session_id=meeting.local_session_id or payload.local_session_id,
        status=meeting.status,
        started_at=meeting.started_at,
        ended_at=meeting.ended_at,
        created=created,
    )


@device_agent_router.post(
    "/sessions/{meeting_id}/finish",
    response_model=DeviceSessionFinishResponse,
)
def finish_device_session(
    meeting_id: uuid.UUID,
    payload: DeviceSessionFinishRequest,
    current_device: IoTDevice = Depends(get_current_device),
    db: Session = Depends(get_db),
) -> DeviceSessionFinishResponse:
    """Close IoT recording session and persist pause intervals."""
    meeting = device_service.finish_device_session(db, current_device, meeting_id, payload)
    return DeviceSessionFinishResponse(
        meeting_id=meeting.id,
        status=meeting.status,
        ended_at=meeting.ended_at,
        pauses_count=len(payload.pauses),
    )
