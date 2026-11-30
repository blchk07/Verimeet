import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.core.exceptions import NotFoundError
from app.core.i18n import format_timecode
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.knowledge import MeetingMarker
from app.models.user import User
from app.schemas.marker import MarkerCreate, MarkerResponse
from app.services import marker_service, meeting_service

router = APIRouter(prefix="/meetings/{meeting_id}/markers", tags=["markers"])


def _to_response(marker: MeetingMarker) -> MarkerResponse:
    return MarkerResponse(
        id=marker.id,
        meeting_id=marker.meeting_id,
        created_by_id=marker.created_by_id,
        marker_type=marker.marker_type,
        event_time_utc=marker.event_time_utc,
        offset_sec=marker.offset_sec,
        timecode=format_timecode(marker.offset_sec),
        label=marker.label,
        photo_sha256=marker.photo_sha256,
        has_photo=marker.photo_storage_key is not None,
        created_at=marker.created_at,
    )


@router.post("", response_model=MarkerResponse, status_code=status.HTTP_201_CREATED)
def add_moment_marker(
    meeting_id: uuid.UUID,
    payload: MarkerCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MarkerResponse:
    """Create an important moment bookmark anchored to meeting time offset."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    marker = marker_service.create_moment_marker(db, meeting, current_user.id, payload)
    return _to_response(marker)


@router.post("/photo", response_model=MarkerResponse, status_code=status.HTTP_201_CREATED)
def upload_whiteboard_photo(
    meeting_id: uuid.UUID,
    file: UploadFile = File(...),
    event_time_utc: datetime = Form(...),
    offset_sec: float | None = Form(default=None, ge=0),
    label: str | None = Form(default=None, max_length=255),
    x_checksum_sha256: str | None = Header(default=None, alias="X-Checksum-SHA256"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> MarkerResponse:
    """Upload a whiteboard photo anchored to the corresponding second of the meeting."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    marker = marker_service.upload_whiteboard_photo(
        db,
        meeting,
        current_user.id,
        file,
        storage,
        event_time_utc=event_time_utc,
        offset_sec=offset_sec,
        label=label,
        expected_sha256=x_checksum_sha256,
    )
    return _to_response(marker)


@router.get("", response_model=list[MarkerResponse])
def list_markers(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MarkerResponse]:
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    markers = marker_service.list_markers(db, meeting_id)
    return [_to_response(m) for m in markers]


@router.get("/{marker_id}/photo")
def download_whiteboard_photo(
    meeting_id: uuid.UUID,
    marker_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> FileResponse:
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    marker = marker_service.get_marker(db, meeting_id, marker_id)
    if not marker.photo_storage_key:
        raise NotFoundError("marker_photo_missing")
    path = storage.resolve_path(marker.photo_storage_key)
    return FileResponse(path=path)


@router.delete("/{marker_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_marker(
    meeting_id: uuid.UUID,
    marker_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> None:
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    marker = marker_service.get_marker(db, meeting_id, marker_id)
    marker_service.delete_marker(db, marker, storage)
