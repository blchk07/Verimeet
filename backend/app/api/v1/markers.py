import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, Header, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_actor, get_current_user, get_storage
from app.core.exceptions import NotFoundError
from app.core.i18n import format_timecode
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.device import IoTDevice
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


@router.post(
    "",
    response_model=MarkerResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Додати мітку «Важливий момент»",
)
def add_moment_marker(
    meeting_id: uuid.UUID,
    payload: MarkerCreate,
    actor: tuple[User | None, IoTDevice | None] = Depends(get_actor),
    db: Session = Depends(get_db),
) -> MarkerResponse:
    """Зберігає мітку моменту (від користувача або IoT-пристрою) з ідемпотентним захистом від дублікатів."""
    user, device = actor
    meeting = meeting_service.get_meeting_for_actor(
        db, meeting_id, user, device, require_edit=True
    )
    creator_id = user.id if user is not None else meeting.owner_id
    marker = marker_service.create_moment_marker(db, meeting, creator_id, payload)
    return _to_response(marker)


@router.post(
    "/photo",
    response_model=MarkerResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Завантажити фото маркерної дошки",
)
def upload_whiteboard_photo(
    meeting_id: uuid.UUID,
    file: UploadFile = File(..., description="Зображення дошки або схеми."),
    event_time_utc: datetime = Form(..., description="Час створення знімка (UTC)."),
    offset_sec: float | None = Form(default=None, ge=0, description="Необов’язкове зміщення в секундах (інакше — за формулою 2.4)."),
    label: str | None = Form(default=None, max_length=255, description="Короткий підпис фото."),
    x_checksum_sha256: str | None = Header(default=None, alias="X-Checksum-SHA256", description="Очікуваний SHA-256 хеш зображення."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> MarkerResponse:
    """Прикріплює фото дошки до відповідної секунди зустрічі (із перевіркою SHA-256)."""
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


@router.get("", response_model=list[MarkerResponse], summary="Список міток і фото зустрічі")
def list_markers(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MarkerResponse]:
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    markers = marker_service.list_markers(db, meeting_id)
    return [_to_response(m) for m in markers]


@router.get("/{marker_id}/photo", summary="Завантажити файл фото дошки")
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


@router.delete("/{marker_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Видалити мітку")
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
