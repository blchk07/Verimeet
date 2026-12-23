import uuid
from typing import Literal

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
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
    CaInitRequest,
    CertificateInitCaResponse,
    CertificateIssuedResponse,
    CertificateResponse,
    CertificateRevokeRequest,
    DeviceCertIssueRequest,
    ServerCertIssueRequest,
    SystemSettingResponse,
    SystemSettingUpdateRequest,
    SystemSettingUpdateResponse,
    SystemStatsResponse,
)
from app.schemas.auth import UserResponse
from app.services import (
    admin_service,
    backup_service,
    certificate_service,
    export_import_service,
    settings_service,
)

router = APIRouter(prefix="/admin", tags=["administration"])


@router.get("/users", response_model=list[UserResponse], summary="Список користувачів (адмін)")
def admin_list_users(
    request: Request,
    role: Literal["admin", "organizer", "participant"] | None = Query(default=None, description="Фільтр за роллю."),
    is_active: bool | None = Query(default=None, description="Фільтр активних/заблокованих користувачів."),
    q: str | None = Query(default=None, max_length=100, description="Пошук за email або іменем."),
    sort_by: Literal["name_asc", "name_desc", "created_desc"] = Query(default="name_asc", description="Сортування з урахуванням української абетки (ґ, є, і, ї)."),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[UserResponse]:
    """Повертає список усіх користувачів із фільтрами та локалізованим сортуванням."""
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


@router.post(
    "/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Створити користувача з будь-якою роллю",
)
def admin_create_user(
    payload: AdminUserCreate,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Дозволяє адміністратору створювати облікові записи, включно з роллю admin."""
    created = admin_service.create_user_admin(db, payload, admin_user)
    return UserResponse.model_validate(created)


@router.patch("/users/{user_id}", response_model=UserResponse, summary="Змінити роль або статус користувача")
def admin_update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Змінює роль чи блокування (із захистом від видалення останнього адміністратора)."""
    updated = admin_service.update_user_admin(db, user_id, payload, admin_user)
    return UserResponse.model_validate(updated)


@router.get("/settings", response_model=list[SystemSettingResponse], summary="Системні налаштування")
def admin_list_settings(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SystemSettingResponse]:
    """Повертає системні параметри: ваги формули 2.2, поріг VAD, ліміти файлів, параметри RAG."""
    rows = settings_service.list_settings(db)
    return [SystemSettingResponse.model_validate(r) for r in rows]


@router.put("/settings/{key}", response_model=SystemSettingUpdateResponse, summary="Оновити системний параметр")
def admin_update_setting(
    key: str,
    payload: SystemSettingUpdateRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SystemSettingUpdateResponse:
    """Оновлює налаштування; при зміні priority_weights автоматично перераховує пріоритет усіх задач."""
    row, recalculated = settings_service.update_setting(
        db, key, payload.value, admin_user, description=payload.description
    )
    return SystemSettingUpdateResponse(
        setting=SystemSettingResponse.model_validate(row),
        recalculated_tasks=recalculated,
    )


@router.get("/audit-logs", response_model=list[AuditLogResponse], summary="Журнал аудиту подій")
def admin_list_audit_logs(
    request: Request,
    action: str | None = Query(default=None, max_length=64, description="Фільтр за назвою дії (наприклад, meeting.process)."),
    entity_type: str | None = Query(default=None, max_length=64, description="Тип сутності (meeting, user, certificate тощо)."),
    user_id: uuid.UUID | None = Query(default=None, description="Фільтр за користувачем."),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[AuditLogResponse]:
    """Перегляд незмінного журналу дій системи з локалізованими часовими мітками."""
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


@router.get("/system/stats", response_model=SystemStatsResponse, summary="Статистика системи та сховища")
def admin_system_stats(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> SystemStatsResponse:
    """Агрегована статистика, обсяг файлів та попередження щодо вільної пам’яті пристроїв MicroSD."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return admin_service.get_system_stats(db, admin_user, storage, locale_override=locale)


@router.post(
    "/backups",
    response_model=BackupInfo,
    status_code=status.HTTP_201_CREATED,
    summary="Створити резервну копію (ZIP + SHA-256)",
)
def admin_create_backup(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> BackupInfo:
    """Створює ZIP-архів таблиць БД і системних налаштувань із контрольною сумою SHA-256."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return backup_service.create_backup(db, storage, admin_user, locale_override=locale)


@router.get("/backups", response_model=list[BackupInfo], summary="Список резервних копій")
def admin_list_backups(
    request: Request,
    admin_user: User = Depends(require_roles("admin")),
    storage: LocalFileStorage = Depends(get_storage),
) -> list[BackupInfo]:
    """Повертає перелік створених ZIP-бекапів."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=admin_user.locale)
    return backup_service.list_backups(storage, admin_user, locale_override=locale)


@router.get("/backups/{backup_id}/download", summary="Завантажити ZIP-бекап")
def admin_download_backup(
    backup_id: str,
    _: User = Depends(require_roles("admin")),
    storage: LocalFileStorage = Depends(get_storage),
) -> FileResponse:
    """Завантажує вказаний архів резервної копії."""
    path = backup_service.get_backup_path(storage, backup_id)
    return FileResponse(path=path, media_type="application/zip", filename=path.name)


@router.post("/backups/{backup_id}/restore", response_model=BackupRestoreResponse, summary="Відновити дані з бекапу")
def admin_restore_backup(
    backup_id: str,
    payload: BackupRestoreRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> BackupRestoreResponse:
    """Перевіряє SHA-256 архіву та відновлює налаштування або повний знімок бази даних."""
    return backup_service.restore_backup(
        db, storage, backup_id, admin_user, scope=payload.scope
    )


@router.get("/export", summary="Експорт даних системи (JSON / CSV)")
def admin_export_data(
    scope: Literal["settings", "meetings", "full"] = Query(default="full", description="Що експортувати: settings, meetings або full."),
    format: Literal["json", "csv"] = Query(default="json", description="Формат файлу: json або UTF-8 csv."),
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> Response:
    """Експортує налаштування та/або архів зустрічей у форматі JSON чи CSV."""
    data, media_type, filename = export_import_service.export_admin_data(
        db, scope=scope, fmt=format
    )
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import", response_model=AdminImportResponse, summary="Імпорт даних із JSON")
def admin_import_data(
    payload: AdminImportRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminImportResponse:
    """Імпортує системні налаштування та/або зустрічі з JSON-пакета."""
    return export_import_service.import_admin_data(db, payload, admin_user)


@router.get("/certificates", response_model=list[CertificateResponse], summary="Список сертифікатів X.509")
def admin_list_certificates(
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[CertificateResponse]:
    """Перелік кореневих CA, серверних TLS та клієнтських mTLS сертифікатів IoT-пристроїв."""
    return certificate_service.list_certificates(db)


@router.post(
    "/certificates/ca",
    response_model=CertificateInitCaResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ініціалізувати кореневий CA",
)
def admin_init_ca(
    payload: CaInitRequest = Body(default_factory=CaInitRequest),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> CertificateInitCaResponse:
    """Створює внутрішній VeriMeet Root CA або повертає вже активний."""
    cert, created = certificate_service.init_or_get_ca(
        db,
        storage,
        admin_user,
        common_name=payload.common_name,
        valid_days=payload.valid_days,
    )
    return CertificateInitCaResponse(certificate=cert, created=created)


@router.post(
    "/certificates/server",
    response_model=CertificateIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Випустити серверний TLS-сертифікат",
)
def admin_issue_server_certificate(
    payload: ServerCertIssueRequest = Body(default_factory=ServerCertIssueRequest),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> CertificateIssuedResponse:
    """Випускає TLS-сертифікат для HTTPS-сервера, підписаний VeriMeet Root CA."""
    return certificate_service.issue_server_certificate(
        db,
        storage,
        admin_user,
        common_name=payload.common_name,
        san_dns=payload.san_dns,
        san_ips=payload.san_ips,
        valid_days=payload.valid_days,
    )


@router.post(
    "/certificates/device/{device_id}",
    response_model=CertificateIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Випустити mTLS-сертифікат для IoT",
)
def admin_issue_device_certificate(
    device_id: uuid.UUID,
    payload: DeviceCertIssueRequest = Body(default_factory=DeviceCertIssueRequest),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> CertificateIssuedResponse:
    """Випускає клієнтський mTLS-сертифікат для конкретної плати Raspberry Pi."""
    return certificate_service.issue_device_certificate(
        db,
        storage,
        admin_user,
        device_id,
        valid_days=payload.valid_days,
    )


@router.get("/certificates/{cert_id}/pem", summary="Завантажити публічний PEM-сертифікат")
def admin_download_certificate_pem(
    cert_id: uuid.UUID,
    _: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
    storage: LocalFileStorage = Depends(get_storage),
) -> Response:
    """Завантажує публічну частину X.509 сертифіката (приватні ключі ніколи не віддаються)."""
    pem_bytes, filename = certificate_service.get_certificate_pem(db, storage, cert_id)
    return Response(
        content=pem_bytes,
        media_type="application/x-pem-file",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/certificates/{cert_id}/revoke", response_model=CertificateResponse, summary="Відкликати сертифікат")
def admin_revoke_certificate(
    cert_id: uuid.UUID,
    payload: CertificateRevokeRequest = Body(default_factory=CertificateRevokeRequest),
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> CertificateResponse:
    """Відкликає активний X.509 сертифікат і записує подію в журнал аудиту."""
    return certificate_service.revoke_certificate(
        db, cert_id, admin_user, reason=payload.reason
    )
