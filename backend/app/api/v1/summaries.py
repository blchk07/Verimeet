import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.i18n import format_timecode
from app.db.session import get_db
from app.models.knowledge import SummaryItem
from app.models.user import User
from app.schemas.knowledge import SummaryBatchRequest, SummaryItemResponse
from app.services import knowledge_service, meeting_service

router = APIRouter(prefix="/meetings/{meeting_id}/summary", tags=["summaries"])


def _to_response(item: SummaryItem) -> SummaryItemResponse:
    start_tc = format_timecode(item.start_sec).strip("[]")
    end_tc = format_timecode(item.end_sec).strip("[]")
    return SummaryItemResponse(
        id=item.id,
        meeting_id=item.meeting_id,
        section_type=item.section_type,
        content=item.content,
        start_sec=item.start_sec,
        end_sec=item.end_sec,
        timecode=f"[{start_tc} - {end_tc}]",
        model_name=item.model_name,
        created_at=item.created_at,
    )


@router.post(
    "",
    response_model=list[SummaryItemResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Додати пункти підсумку",
)
def add_summary_items(
    meeting_id: uuid.UUID,
    payload: SummaryBatchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SummaryItemResponse]:
    """Зберігає тези підсумку, перевіряючи, що часовий інтервал існує в межах аудіозапису."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    items = knowledge_service.create_summary_items(db, meeting_id, payload.items)
    return [_to_response(item) for item in items]


@router.get("", response_model=list[SummaryItemResponse], summary="Отримати підсумок зустрічі")
def list_summary(
    meeting_id: uuid.UUID,
    section_type: str | None = Query(default=None, description="Фільтр: key_point, decision або open_question."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SummaryItemResponse]:
    """Повертає пункти підсумку зустрічі з перевіреними таймкодами [MM:SS - MM:SS]."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    items = knowledge_service.list_summary_items(db, meeting_id, section_type=section_type)
    return [_to_response(item) for item in items]
