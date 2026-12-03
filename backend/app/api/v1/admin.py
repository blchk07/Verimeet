import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_storage, require_roles
from app.core.i18n import resolve_locale
from app.core.storage import LocalFileStorage
from app.db.session import get_db
from app.models.user import User
from app.schemas.admin import (
    AdminImportRequest,
    AdminImportResponse,
    AdminUserCreate,
    AdminUserUpdate,
    AuditLogResponse,
    BackupInfo,
    BackupRestoreRequest,
    BackupRestoreResponse,
    SystemSettingResponse,
    SystemSettingUpdateRequest,
    SystemSettingUpdateResponse,
    SystemStatsResponse,
)
from app.schemas.auth import UserResponse
from app.services import (
    admin_service,
    backup_service,
    export_import_service,
    settings_service,
)

router = APIRouter(prefix="/admin", tags=["administration"])


@router.get("/users", response_model=list[UserResponse])
def admin_list_users(
    request: Request,
    role: Literal["admin", "organizer", "participant"] | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    q: str | None = Query(default=None, max_length=100),
    sort_by: Literal["name_asc", "name_desc", "created_desc"] = Query(default="name_asc"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[UserResponse]:
    """List users with role/status filters and Ukrainian/English locale collation."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    users = admin_service.list_users_admin(
        db,
        role=role,
        is_active=is_active,
        q=q,
        sort_by=sort_by,
        locale=locale,
        limit=limit,
        offset=offset,
    )
    return [UserResponse.model_validate(u) for u in users]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def admin_create_user(
    payload: AdminUserCreate,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Create a user account with any role including administrator."""
    created = admin_service.create_user_admin(db, payload, admin_user)
    return UserResponse.model_validate(created)


@router.patch("/users/{user_id}", response_model=UserResponse)
def admin_update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Modify user role or active status with last-admin protection."""
    updated = admin_service.update_user_admin(db, user_id, payload, admin_user)
    return UserResponse.model_validate(updated)


@router.get("/settings", response_model=list[SystemSettingResponse])
def admin_list_settings(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SystemSettingResponse]:
    """List system configuration parameters (weights, VAD threshold, limits, RAG config)."""
    rows = settings_service.list_settings(db)
    return [SystemSettingResponse.model_validate(r) for r in rows]


@router.put("/settings/{key}", response_model=SystemSettingUpdateResponse)
def admin_update_setting(
    key: str,
    payload: SystemSettingUpdateRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SystemSettingUpdateResponse:
    """Update a system setting; updating priority_weights recalculates task scores."""
    row, recalculated = settings_service.update_setting(
        db, key, payload.value, admin_user, description=payload.description
    )
    return SystemSettingUpdateResponse(
        setting=SystemSettingResponse.model_validate(row),
        recalculated_tasks=recalculated,
    )


@router.get("/audit-logs", response_model=list[AuditLogResponse])
def admin_list_audit_logs(
    request: Request,
    action: str | None = Query(default=None, max_length=64),
    entity_type: str | None = Query(default=None, max_length=64),
    user_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[AuditLogResponse]:
    """Review immutable audit trail entries with localized timestamps."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return admin_service.list_audit_logs(
        db,
        admin_user,
        action=action,
        entity_type=entity_type,
        user_id=user_id,
        locale_override=locale,
        limit=limit,
        offset=offset,
    )


@router.get("/system/stats", response_model=SystemStatsResponse)
def admin_system_stats(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> SystemStatsResponse:
    """Return system statistics, storage metrics, and Raspberry Pi MicroSD warnings."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return admin_service.get_system_stats(db, admin_user, storage, locale_override=locale)


@router.post("/backups", response_model=BackupInfo, status_code=status.HTTP_201_CREATED)
def admin_create_backup(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> BackupInfo:
    """Create a SHA-256 verified ZIP backup of database tables and system settings."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return backup_service.create_backup(db, storage, admin_user, locale_override=locale)


@router.get("/backups", response_model=list[BackupInfo])
def admin_list_backups(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    storage: LocalFileStorage = Depends(get_storage),
) -> list[BackupInfo]:
    """List available ZIP backup archives."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return backup_service.list_backups(storage, admin_user, locale_override=locale)


@router.get("/backups/{backup_id}/download")
def admin_download_backup(
    backup_id: str,
    _: User = Depends(require_roles("admin")),
    storage: LocalFileStorage = Depends(get_storage),
) -> FileResponse:
    """Download a backup ZIP archive."""
    path = backup_service.get_backup_path(storage, backup_id)
    return FileResponse(path=path, media_type="application/zip", filename=path.name)


@router.post("/backups/{backup_id}/restore", response_model=BackupRestoreResponse)
def admin_restore_backup(
    backup_id: str,
    payload: BackupRestoreRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> BackupRestoreResponse:
    """Verify SHA-256 checksum and restore settings or full database snapshot."""
    return backup_service.restore_backup(
        db, storage, backup_id, admin_user, scope=payload.scope
    )


@router.get("/export")
def admin_export_data(
    scope: Literal["settings", "meetings", "full"] = Query(default="full"),
    format: Literal["json", "csv"] = Query(default="json"),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> Response:
    """Export system settings or meetings archive in JSON or UTF-8 CSV."""
    data, media_type, filename = export_import_service.export_admin_data(
        db, scope=scope, fmt=format
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import", response_model=AdminImportResponse)
def admin_import_data(
    payload: AdminImportRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminImportResponse:
    """Import system settings and/or archived meetings from JSON payload."""
    return export_import_service.import_admin_data(db, payload, admin_user)
