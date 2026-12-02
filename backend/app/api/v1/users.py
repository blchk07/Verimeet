from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_roles
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import UserResponse, UserUpdateRequest
from app.services import auth_service, export_import_service

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserResponse)
def read_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return profile of the currently authenticated user."""
    return UserResponse.model_validate(current_user)


@router.patch("/me", response_model=UserResponse)
def update_me(
    payload: UserUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Update profile name or i18n preferences (locale, timezone, unit_system)."""
    user = auth_service.update_user_profile(db, current_user, payload)
    return UserResponse.model_validate(user)


@router.get("/me/export")
def export_my_gdpr_data(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Export all personal data held for the authenticated user (GDPR data portability)."""
    return export_import_service.export_user_gdpr_data(db, current_user)


@router.get("", response_model=list[UserResponse])
def list_users(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_roles("organizer", "admin")),
    db: Session = Depends(get_db),
) -> list[UserResponse]:
    """List registered users (restricted to organizers and administrators)."""
    users = auth_service.list_users(db, limit=limit, offset=offset)
    return [UserResponse.model_validate(u) for u in users]
