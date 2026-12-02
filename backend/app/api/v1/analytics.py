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


@router.get("/meetings/{meeting_id}/analytics", response_model=MeetingAnalyticsResponse)
def get_meeting_analytics(
    meeting_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MeetingAnalyticsResponse:
    """Compute statistical meeting analytics with localized timestamps and units (MF-8)."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user)
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=current_user.locale)
    return analytics_service.get_meeting_analytics(
        db, meeting, current_user, locale_override=locale
    )


@router.get("/analytics/overview", response_model=WorkspaceAnalyticsResponse)
def get_workspace_analytics(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceAnalyticsResponse:
    """Return aggregate analytics across all meetings accessible to the current user."""
    return analytics_service.get_workspace_analytics(db, current_user)


@router.get("/meetings/{meeting_id}/export")
def export_meeting_data(
    meeting_id: uuid.UUID,
    request: Request,
    format: Literal["json", "csv", "markdown"] = Query(default="json"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Export meeting transcript, summary, tasks, consent, and analytics in JSON/CSV/Markdown."""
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
