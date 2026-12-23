import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_actor, get_current_user
from app.db.session import get_db
from app.models.device import IoTDevice
from app.models.user import User
from app.schemas.consent import ConsentCreateRequest, ConsentResponse
from app.services import consent_service, meeting_service

router = APIRouter(prefix="/meetings/{meeting_id}/consent", tags=["consents"])


@router.post(
    "",
    response_model=ConsentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Зафіксувати згоду на запис",
)
def record_consent(
    meeting_id: uuid.UUID,
    payload: ConsentCreateRequest,
    actor: tuple[User | None, IoTDevice | None] = Depends(get_actor),
    db: Session = Depends(get_db),
) -> ConsentResponse:
    """Реєструє явну згоду учасників і підтвердження ввімкненого світлодіода (вимога LE-1)."""
    user, device = actor
    meeting = meeting_service.get_meeting_for_actor(
        db, meeting_id, user, device, require_edit=True
    )
    consent = consent_service.create_consent(db, meeting, payload, user=user, device=device)
    return ConsentResponse.model_validate(consent)


@router.get("", response_model=ConsentResponse, summary="Переглянути запис згоди")
def read_consent(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConsentResponse:
    """Повертає збережене підтвердження згоди для доступної зустрічі."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    consent = consent_service.get_consent(db, meeting_id)
    return ConsentResponse.model_validate(consent)
