from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.core.i18n import format_datetime_local, format_storage_bytes
from app.core.storage import LocalFileStorage
from app.db.base import Base
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.admin import BackupInfo, BackupRestoreResponse
from app.services import priority_service

BACKUP_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")

SNAPSHOT_TABLE_ORDER = [
    "users",
    "iot_devices",
    "meetings",
    "meeting_participants",
    "recording_consents",
    "recording_pauses",
    "audio_files",
    "transcript_segments",
    "summary_items",
    "tasks",
    "meeting_markers",
    "security_certificates",
    "audit_log",
    "system_settings",
]


def _serialize_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, datetime):
        return val.isoformat()
    if hasattr(val, "tolist"):
        return [float(x) for x in val.tolist()]
    if isinstance(val, (list, tuple)):
        return [_serialize_value(x) for x in val]
    return val


def _deserialize_column_value(col: sa.Column[Any], val: Any) -> Any:
    if val is None:
        return None
    col_type = col.type
    if isinstance(col_type, sa.Uuid) and isinstance(val, str):
        return uuid.UUID(val)
    if isinstance(col_type, sa.DateTime) and isinstance(val, str):
        dt = datetime.fromisoformat(val)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return val


def create_backup(
    db: Session,
    storage: LocalFileStorage,
    actor_user: User,
    *,
    locale_override: str | None = None,
) -> BackupInfo:
    """Create a SHA-256 verified ZIP snapshot of all database tables and system settings."""
    now = datetime.now(timezone.utc)
    backup_id = f"verimeet_{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"

    tables_data: dict[str, list[dict[str, Any]]] = {}
    row_counts: dict[str, int] = {}

    for table_name in SNAPSHOT_TABLE_ORDER:
        table = Base.metadata.tables.get(table_name)
        if table is None:
            continue
        cols = [c for c in table.columns if c.name != "search_vector"]
        rows = db.execute(select(*cols)).mappings().all()
        serialized_rows = [
            {col.name: _serialize_value(row[col.name]) for col in cols}
            for row in rows
        ]
        tables_data[table_name] = serialized_rows
        row_counts[table_name] = len(serialized_rows)

    snapshot_bytes = json.dumps(tables_data, ensure_ascii=False, indent=2).encode("utf-8")
    snapshot_sha256 = hashlib.sha256(snapshot_bytes).hexdigest()

    manifest = {
        "backup_id": backup_id,
        "created_at_utc": now.isoformat(),
        "created_by_id": str(actor_user.id),
        "app_version": settings.app_version,
        "snapshot_sha256": snapshot_sha256,
        "row_counts": row_counts,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr("snapshot.json", snapshot_bytes)

    stored = storage.save_bytes("backups", f"{backup_id}.zip", buf.getvalue())

    try:
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="admin.backup_create",
                entity_type="backup",
                details={
                    "backup_id": backup_id,
                    "snapshot_sha256": snapshot_sha256,
                    "size_bytes": stored.size_bytes,
                },
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    eff_locale = locale_override or actor_user.locale
    return BackupInfo(
        backup_id=backup_id,
        filename=f"{backup_id}.zip",
        size_bytes=stored.size_bytes,
        size_formatted=format_storage_bytes(
            stored.size_bytes, actor_user.unit_system, eff_locale
        ),
        snapshot_sha256=snapshot_sha256,
        created_at_utc=manifest["created_at_utc"],
        created_at_local=format_datetime_local(now, actor_user.timezone, eff_locale),
        row_counts=row_counts,
    )


def get_backup_path(storage: LocalFileStorage, backup_id: str) -> Path:
    """Safely resolve an existing backup ZIP file inside storage/backups."""
    if not BACKUP_ID_RE.match(backup_id):
        raise NotFoundError("backup_not_found")
    try:
        return storage.resolve_path(f"backups/{backup_id}.zip")
    except NotFoundError as exc:
        raise NotFoundError("backup_not_found") from exc


def list_backups(
    storage: LocalFileStorage,
    admin_user: User,
    *,
    locale_override: str | None = None,
) -> list[BackupInfo]:
    """List available ZIP backups sorted newest first."""
    backups_dir = (storage.base_dir / "backups").resolve()
    if not backups_dir.exists():
        return []

    eff_locale = locale_override or admin_user.locale
    items: list[BackupInfo] = []
    for path in sorted(backups_dir.glob("*.zip"), reverse=True):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            created_dt = datetime.fromisoformat(manifest["created_at_utc"])
            size_bytes = path.stat().st_size
            items.append(
                BackupInfo(
                    backup_id=manifest["backup_id"],
                    filename=path.name,
                    size_bytes=size_bytes,
                    size_formatted=format_storage_bytes(
                        size_bytes, admin_user.unit_system, eff_locale
                    ),
                    snapshot_sha256=manifest["snapshot_sha256"],
                    created_at_utc=manifest["created_at_utc"],
                    created_at_local=format_datetime_local(
                        created_dt, admin_user.timezone, eff_locale
                    ),
                    row_counts=manifest.get("row_counts", {}),
                )
            )
        except (zipfile.BadZipFile, KeyError, ValueError, OSError):
            continue
    return items


def restore_backup(
    db: Session,
    storage: LocalFileStorage,
    backup_id: str,
    actor_user: User,
    *,
    scope: Literal["settings", "full"] = "settings",
) -> BackupRestoreResponse:
    """Verify SHA-256 integrity of a ZIP backup and restore settings or full DB snapshot."""
    path = get_backup_path(storage, backup_id)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            snapshot_bytes = zf.read("snapshot.json")
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise BadRequestError("backup_corrupted") from exc

    actual_sha = hashlib.sha256(snapshot_bytes).hexdigest()
    if actual_sha != manifest.get("snapshot_sha256"):
        raise BadRequestError("backup_corrupted")

    try:
        tables_data: dict[str, list[dict[str, Any]]] = json.loads(
            snapshot_bytes.decode("utf-8")
        )
    except ValueError as exc:
        raise BadRequestError("backup_corrupted") from exc

    restored_counts: dict[str, int] = {}
    recalculated_tasks = 0

    try:
        if scope == "settings":
            settings_table = Base.metadata.tables["system_settings"]
            rows = tables_data.get("system_settings", [])
            db.execute(sa.delete(settings_table))
            if rows:
                parsed = [
                    {
                        col.name: _deserialize_column_value(col, row.get(col.name))
                        for col in settings_table.columns
                    }
                    for row in rows
                ]
                db.execute(sa.insert(settings_table), parsed)
            restored_counts["system_settings"] = len(rows)
        else:
            existing_tables = [t for t in SNAPSHOT_TABLE_ORDER if t in Base.metadata.tables]
            for table_name in reversed(existing_tables):
                db.execute(sa.delete(Base.metadata.tables[table_name]))

            for table_name in existing_tables:
                table = Base.metadata.tables[table_name]
                rows = tables_data.get(table_name, [])
                if rows:
                    cols = [c for c in table.columns if c.name != "search_vector"]
                    parsed = [
                        {
                            col.name: _deserialize_column_value(col, row.get(col.name))
                            for col in cols
                        }
                        for row in rows
                    ]
                    db.execute(sa.insert(table), parsed)
                restored_counts[table_name] = len(rows)

        actor_id = actor_user.id if db.get(User, actor_user.id) is not None else None
        db.add(
            AuditLog(
                user_id=actor_id,
                action="admin.backup_restore",
                entity_type="backup",
                details={
                    "backup_id": backup_id,
                    "scope": scope,
                    "restored_tables": restored_counts,
                },
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    if scope == "settings":
        recalculated_tasks = priority_service.recalculate_all_tasks(db)

    return BackupRestoreResponse(
        backup_id=backup_id,
        scope=scope,
        restored_tables=restored_counts,
        recalculated_tasks=recalculated_tasks,
    )
