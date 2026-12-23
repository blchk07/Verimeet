import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage, require_roles
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.user import User
from app.schemas.marker import MeetingTimelineResponse
from app.schemas.meeting import (
    MeetingCreate,
    MeetingResponse,
    MeetingUpdate,
    ParticipantAddRequest,
    ParticipantResponse,
    PauseResponse,
)
from app.services import meeting_service, timeline_service

router = APIRouter(prefix="/meetings", tags=["meetings"])


@router.post(
    "",
    response_model=MeetingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Створити зустріч",
)
def create_meeting(
    payload: MeetingCreate,
    current_user: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> MeetingResponse:
    """Створює нову зустріч вручну (для запису з IoT-пристрою зустріч створюється автоматично)."""
    meeting = meeting_service.create_meeting(db, current_user, payload)
    return MeetingResponse.model_validate(meeting)


@router.get("", response_model=list[MeetingResponse], summary="Список доступних зустрічей")
def list_meetings(
    q: str | None = Query(default=None, max_length=100, description="Пошук за назвою або описом зустрічі."),
    status_filter: str | None = Query(default=None, alias="status", description="Фільтр за статусом (created, recording, uploaded, processed)."),
    sort_by: Literal["created_desc", "title_asc", "title_desc"] = Query(default="created_desc", description="Сортування (із урахуванням української абетки ґ, є, і, ї)."),
    limit: int = Query(default=50, ge=1, le=100, description="Максимум записів."),
    offset: int = Query(default=0, ge=0, description="Зсув для пагінації."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MeetingResponse]:
    """Повертає зустрічі, до яких поточний користувач має доступ (власні або спільні)."""
    meetings = meeting_service.list_accessible_meetings(
        db,
        current_user,
        q=q,
        status_filter=status_filter,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )
    return [MeetingResponse.model_validate(m) for m in meetings]


@router.get("/{meeting_id}", response_model=MeetingResponse, summary="Деталі зустрічі")
def get_meeting(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingResponse:
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user)
    return MeetingResponse.model_validate(meeting)


@router.patch("/{meeting_id}", response_model=MeetingResponse, summary="Оновити назву або опис зустрічі")
def update_meeting(
    meeting_id: uuid.UUID,
    payload: MeetingUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingResponse:
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    updated = meeting_service.update_meeting(db, meeting, payload)
    return MeetingResponse.model_validate(updated)


@router.delete(
    "/{meeting_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Повне видалення зустрічі (GDPR)",
)
def delete_meeting(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> None:
    """Безповоротно видаляє зустріч, транскрипт, завдання, мітки та аудіофайли з диска і БД."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_owner=True)
    meeting_service.delete_meeting_gdpr(db, meeting, current_user, storage=storage)


@router.post(
    "/{meeting_id}/participants",
    response_model=ParticipantResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Додати учасника до зустрічі",
)
def add_participant(
    meeting_id: uuid.UUID,
    payload: ParticipantAddRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ParticipantResponse:
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_owner=True)
    participant = meeting_service.add_participant(db, meeting, payload)
    return ParticipantResponse.model_validate(participant)


@router.get(
    "/{meeting_id}/participants",
    response_model=list[ParticipantResponse],
    summary="Список учасників зустрічі",
)
def list_participants(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ParticipantResponse]:
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    participants = meeting_service.list_participants(db, meeting_id)
    return [ParticipantResponse.model_validate(p) for p in participants]


@router.delete(
    "/{meeting_id}/participants/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Видалити учасника із зустрічі",
)
def remove_participant(
    meeting_id: uuid.UUID,
    user_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_owner=True)
    meeting_service.remove_participant(db, meeting_id, user_id)


@router.get("/{meeting_id}/pauses", response_model=list[PauseResponse], summary="Інтервали пауз запису")
def list_pauses(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[PauseResponse]:
    """Повертає інтервали пауз із IoT-пристрою, які віднімаються при обчисленні таймкодів міток (ф. 2.4)."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    pauses = meeting_service.list_meeting_pauses(db, meeting_id)
    return [
        PauseResponse(
            id=p.id,
            meeting_id=p.meeting_id,
            paused_at=p.paused_at,
            resumed_at=p.resumed_at,
            duration_sec=(p.resumed_at - p.paused_at).total_seconds(),
        )
        for p in pauses
    ]


@router.get(
    "/{meeting_id}/timeline",
    response_model=MeetingTimelineResponse,
    summary="Таймлайн зустрічі з мітками й паузами",
)
def get_timeline(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingTimelineResponse:
    """Зведена хронологія зустрічі: репліки, паузи, мітки та фото дошки зі зміщенням за формулою 2.4."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user)
    return timeline_service.build_meeting_timeline(db, meeting)
