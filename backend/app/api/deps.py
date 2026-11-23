import uuid
from collections.abc import Callable

from fastapi import Depends, Header, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.i18n import resolve_locale
from app.core.security import decode_access_token, hash_device_token
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.device import IoTDevice
from app.models.user import User

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.api_v1_prefix}/auth/login",
    auto_error=False,
)


def get_storage() -> LocalFileStorage:
    """Provide configured local file storage backend."""
    return LocalFileStorage(settings.storage_path)


def get_request_locale(request: Request) -> str:
    """Determine response locale from Accept-Language header."""
    return resolve_locale(request.headers.get("Accept-Language"))


def _load_user_from_token(db: Session, token: str) -> User:
    payload = decode_access_token(token)
    try:
        user_id = uuid.UUID(payload["sub"])
    except (ValueError, KeyError) as exc:
        raise UnauthorizedError("invalid_token") from exc

    user = db.get(User, user_id)
    if user is None:
        raise UnauthorizedError("invalid_token")
    if not user.is_active:
        raise ForbiddenError("inactive_user")
    return user


def _load_device_from_token(db: Session, raw_token: str) -> IoTDevice:
    token_hash = hash_device_token(raw_token)
    device = db.scalar(select(IoTDevice).where(IoTDevice.token_hash == token_hash))
    if device is None or not device.is_active:
        raise UnauthorizedError("invalid_device_token")
    return device


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Authenticate caller using Bearer JWT token."""
    if not token:
        raise UnauthorizedError("invalid_token")
    return _load_user_from_token(db, token)


def require_roles(*allowed_roles: str) -> Callable[[User], User]:
    """Require the authenticated user to hold one of the specified roles."""

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in allowed_roles:
            raise ForbiddenError("forbidden")
        return current_user

    return dependency


def get_current_device(
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    db: Session = Depends(get_db),
) -> IoTDevice:
    """Authenticate IoT hardware node via X-Device-Token header."""
    if not x_device_token:
        raise UnauthorizedError("invalid_device_token")
    return _load_device_from_token(db, x_device_token)


def get_actor(
    token: str | None = Depends(oauth2_scheme),
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
    db: Session = Depends(get_db),
) -> tuple[User | None, IoTDevice | None]:
    """Authenticate either a JWT user or an IoT device."""
    if token:
        return _load_user_from_token(db, token), None
    if x_device_token:
        return None, _load_device_from_token(db, x_device_token)
    raise UnauthorizedError("invalid_token")
