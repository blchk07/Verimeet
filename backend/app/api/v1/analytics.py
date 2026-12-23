import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.i18n import resolve_locale
from app.db.session import get_db
from app.models.user import User
from app.schemas.analytics import MeetingAnalyticsResponse, WorkspaceAnalyticsResponse
from app.services import analytics_service, export_import_service, meeting_service

router = APIRouter(tags=["analytics-and-export"])


@router.get("/meetings/{meeting_id}/analytics", response_model=MeetingAnalyticsResponse, summary="Аналітика зустрічі (MF-8)")
def get_meeting_analytics(
    meeting_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingAnalyticsResponse:
    """Статистика зустрічі: загальна тривалість, чистий час мовлення, темп (слів/хв), щільність рішень і задач."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user)
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=current_user.locale)
    return analytics_service.get_meeting_analytics(
        db, meeting, current_user, locale_override=locale
    )


@router.get("/analytics/overview", response_model=WorkspaceAnalyticsResponse, summary="Зведена аналітика по всіх зустрічах")
def get_workspace_analytics(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceAnalyticsResponse:
    """Агрегована статистика по всіх доступних користувачу зустрічах."""
    return analytics_service.get_workspace_analytics(db, current_user)


@router.get("/meetings/{meeting_id}/export", summary="Експорт зустрічі (JSON / CSV / Markdown)")
def export_meeting_data(
    meeting_id: uuid.UUID,
    request: Request,
    format: Literal["json", "csv", "markdown"] = Query(default="json", description="Формат вивантаження: json, csv або markdown."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Вивантажує транскрипт, підсумок, завдання, згоду та аналітику зустрічі."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user)
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=current_user.locale)
    content, media_type, filename = export_import_service.export_meeting(
        db, meeting, current_user, fmt=format, locale_override=locale
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
