from __future__ import annotations

import uuid
from collections import Counter
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.i18n import format_datetime_local, format_storage_bytes, locale_sort_key
from app.core.security import hash_password
from app.core.storage import LocalFileStorage
from app.models.certificate import SecurityCertificate
from app.models.device import IoTDevice
from app.models.knowledge import Task, TranscriptSegment
from app.models.meeting import Meeting
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.admin import (
    AdminUserCreate,
    AdminUserUpdate,
    AuditLogResponse,
    LowStorageDeviceInfo,
    SystemStatsResponse,
)

LOW_STORAGE_THRESHOLD_MB = 500


def list_users_admin(
    db: Session,
    *,
    role: str | None = None,
    is_active: bool | None = None,
    q: str | None = None,
    sort_by: str = "name_asc",
    locale: str = "uk",
    limit: int = 50,
    offset: int = 0,
) -> list[User]:
    """List platform users with role/active/search filters and locale-aware sorting."""
    stmt = select(User)
    if role:
        stmt = stmt.where(User.role == role)
    if is_active is not None:
        stmt = stmt.where(User.is_active == is_active)
    if q:
        term = f"%{q.strip()}%"
        stmt = stmt.where(User.full_name.ilike(term) | User.email.ilike(term))

    users = list(db.scalars(stmt))
    if sort_by == "name_desc":
        users.sort(key=lambda u: locale_sort_key(u.full_name, locale), reverse=True)
    elif sort_by == "created_desc":
        users.sort(key=lambda u: u.created_at, reverse=True)
    else:
        users.sort(key=lambda u: locale_sort_key(u.full_name, locale))

    return users[offset : offset + limit]


def create_user_admin(db: Session, data: AdminUserCreate, actor_user: User) -> User:
    """Create a user account with any role (including admin) as administrator."""
    normalized_email = data.email.strip().lower()
    if db.scalar(select(User).where(User.email == normalized_email)) is not None:
        raise ConflictError("email_exists")

    user = User(
        email=normalized_email,
        password_hash=hash_password(data.password),
        full_name=data.full_name.strip(),
        role=data.role,
        locale=data.locale,
        timezone=data.timezone,
        unit_system=data.unit_system,
        is_active=data.is_active,
    )
    try:
        db.add(user)
        db.flush()
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="admin.user_create",
                entity_type="user",
                entity_id=user.id,
                details={"email": user.email, "role": user.role},
            )
        )
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def update_user_admin(
    db: Session,
    user_id: uuid.UUID,
    data: AdminUserUpdate,
    actor_user: User,
) -> User:
    """Update user role, active status, or localization preferences with last-admin protection."""
    target = db.get(User, user_id)
    if target is None:
        raise NotFoundError("user_not_found")

    updates = data.model_dump(exclude_unset=True)
    new_role = updates.get("role", target.role)
    new_active = updates.get("is_active", target.is_active)

    was_active_admin = target.role == "admin" and target.is_active
    will_stay_active_admin = new_role == "admin" and new_active
    if was_active_admin and not will_stay_active_admin:
        active_admins = db.scalar(
            select(func.count(User.id)).where(
                User.role == "admin",
                User.is_active.is_(True),
            )
        )
        if int(active_admins or 0) <= 1:
            raise ConflictError("admin_cannot_demote_last")

    for field, value in updates.items():
        if field == "full_name" and isinstance(value, str):
            value = value.strip()
        setattr(target, field, value)

    try:
        db.add(target)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="admin.user_update",
                entity_type="user",
                entity_id=target.id,
                details=updates,
            )
        )
        db.commit()
        db.refresh(target)
        return target
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_audit_logs(
    db: Session,
    admin_user: User,
    *,
    action: str | None = None,
    entity_type: str | None = None,
    user_id: uuid.UUID | None = None,
    locale_override: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[AuditLogResponse]:
    """Query immutable audit log entries with localized timestamps."""
    stmt = select(AuditLog)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if entity_type:
        stmt = stmt.where(AuditLog.entity_type == entity_type)
    if user_id is not None:
        stmt = stmt.where(AuditLog.user_id == user_id)
    stmt = stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
    rows = list(db.scalars(stmt))
    eff_locale = locale_override or admin_user.locale

    return [
        AuditLogResponse(
            id=row.id,
            user_id=row.user_id,
            device_id=row.device_id,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            details=row.details,
            created_at=row.created_at,
            created_at_local=format_datetime_local(
                row.created_at, admin_user.timezone, eff_locale
            ),
        )
        for row in rows
    ]


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def get_system_stats(
    db: Session,
    admin_user: User,
    storage: LocalFileStorage,
    *,
    locale_override: str | None = None,
) -> SystemStatsResponse:
    """Collect platform health metrics, IoT MicroSD alerts, and storage utilization."""
    users = list(db.scalars(select(User)))
    devices = list(db.scalars(select(IoTDevice)))
    meetings = list(db.scalars(select(Meeting)))
    tasks = list(db.scalars(select(Task)))

    segments_total = int(db.scalar(select(func.count(TranscriptSegment.id))) or 0)
    segments_indexed = int(
        db.scalar(
            select(func.count(TranscriptSegment.id)).where(
                TranscriptSegment.embedding.is_not(None)
            )
        )
        or 0
    )

    low_storage = [
        LowStorageDeviceInfo(
            id=d.id,
            name=d.name,
            hardware_id=d.hardware_id,
            storage_free_mb=d.storage_free_mb,
        )
        for d in devices
        if d.storage_free_mb is not None and d.storage_free_mb < LOW_STORAGE_THRESHOLD_MB
    ]

    meeting_counts = Counter(m.status for m in meetings)
    task_counts = Counter(t.status for t in tasks)
    certs = list(db.scalars(select(SecurityCertificate)))
    certs_revoked = sum(1 for c in certs if c.revoked_at is not None)
    certs_active = len(certs) - certs_revoked
    storage_bytes = _dir_size_bytes(storage.base_dir)
    eff_locale = locale_override or admin_user.locale

    return SystemStatsResponse(
        users_total=len(users),
        users_active=sum(1 for u in users if u.is_active),
        admins_count=sum(1 for u in users if u.role == "admin" and u.is_active),
        devices_total=len(devices),
        devices_active=sum(1 for d in devices if d.is_active),
        devices_recording=sum(1 for d in devices if d.is_recording),
        low_storage_devices=low_storage,
        meetings_total=len(meetings),
        meetings_by_status=dict(meeting_counts),
        transcript_segments_total=segments_total,
        transcript_segments_indexed=segments_indexed,
        tasks_total=len(tasks),
        tasks_by_status=dict(task_counts),
        certificates_active=certs_active,
        certificates_revoked=certs_revoked,
        storage_bytes=storage_bytes,
        storage_formatted=format_storage_bytes(
            storage_bytes, admin_user.unit_system, eff_locale
        ),
    )
