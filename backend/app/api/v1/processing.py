import uuid

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_storage
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.user import User
from app.schemas.processing import MeetingProcessRequest, MeetingProcessResponse
from app.services import meeting_service, processing_service

router = APIRouter(prefix="/meetings/{meeting_id}", tags=["processing"])


@router.post(
    "/process",
    response_model=MeetingProcessResponse,
    summary="Запустити обробку зустрічі (VAD, ASR, резюме, задачі)",
)
def process_meeting_pipeline(
    meeting_id: uuid.UUID,
    payload: MeetingProcessRequest = Body(default_factory=MeetingProcessRequest),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> MeetingProcessResponse:
    """Повний конвеєр обробки: аналіз гучності (VAD), розпізнавання мовлення (ASR / Whisper), векторна індексація, підсумок і виділення задач із пріоритетом (ф. 2.1–2.4)."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    return processing_service.process_meeting(
        db,
        meeting,
        storage,
        current_user,
        payload,
    )
