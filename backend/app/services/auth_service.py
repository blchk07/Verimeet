from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    UnauthorizedError,
)
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.schemas.auth import UserRegisterRequest, UserUpdateRequest


def register_user(db: Session, data: UserRegisterRequest) -> User:
    """Create a new user account with a bcrypt-hashed password."""
    normalized_email = data.email.strip().lower()
    existing = db.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        raise ConflictError("email_exists")

    user = User(
        email=normalized_email,
        password_hash=hash_password(data.password),
        full_name=data.full_name.strip(),
        role=data.role,
        locale=data.locale,
        timezone=data.timezone,
        unit_system=data.unit_system,
    )
    try:
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def authenticate_user(db: Session, email: str, password: str) -> User:
    """Verify credentials and return active user record."""
    normalized_email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        raise UnauthorizedError("invalid_credentials")
    if not user.is_active:
        raise ForbiddenError("inactive_user")
    return user


def update_user_profile(db: Session, user: User, data: UserUpdateRequest) -> User:
    """Update profile name or localization preferences (locale, timezone, unit_system)."""
    updates = data.model_dump(exclude_unset=True)
    for field, value in updates.items():
        if field == "full_name" and isinstance(value, str):
            value = value.strip()
        setattr(user, field, value)

    try:
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_users(db: Session, limit: int = 50, offset: int = 0) -> list[User]:
    """List users for participant selection or administration."""
    stmt = select(User).order_by(User.created_at.asc()).limit(limit).offset(offset)
    return list(db.scalars(stmt))
