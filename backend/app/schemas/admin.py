import uuid
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _validate_tz(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {value}") from exc
    return value


class AdminUserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=150)
    role: Literal["admin", "organizer", "participant"] = "participant"
    locale: Literal["uk", "en"] = "uk"
    timezone: str = Field(default="Europe/Kyiv", max_length=64)
    unit_system: Literal["metric", "imperial"] = "metric"
    is_active: bool = True

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, v: str) -> str:
        return _validate_tz(v)


class AdminUserUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=150)
    role: Literal["admin", "organizer", "participant"] | None = None
    locale: Literal["uk", "en"] | None = None
    timezone: str | None = Field(default=None, max_length=64)
    unit_system: Literal["metric", "imperial"] | None = None
    is_active: bool | None = None

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, v: str | None) -> str | None:
        return _validate_tz(v) if v is not None else None


class SystemSettingResponse(BaseModel):
    key: str
    value: dict[str, Any]
    description: str | None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SystemSettingUpdateRequest(BaseModel):
    value: dict[str, Any]
    description: str | None = Field(default=None, max_length=255)


class SystemSettingUpdateResponse(BaseModel):
    setting: SystemSettingResponse
    recalculated_tasks: int


class AuditLogResponse(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID | None
    device_id: uuid.UUID | None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None
    details: dict[str, Any] | None
    created_at: datetime
    created_at_local: str | None


class LowStorageDeviceInfo(BaseModel):
    id: uuid.UUID
    name: str
    hardware_id: str
    storage_free_mb: int


class SystemStatsResponse(BaseModel):
    users_total: int
    users_active: int
    admins_count: int
    devices_total: int
    devices_active: int
    devices_recording: int
    low_storage_devices: list[LowStorageDeviceInfo]
    meetings_total: int
    meetings_by_status: dict[str, int]
    transcript_segments_total: int
    transcript_segments_indexed: int
    tasks_total: int
    tasks_by_status: dict[str, int]
    certificates_active: int
    certificates_revoked: int
    storage_bytes: int
    storage_formatted: str


class BackupInfo(BaseModel):
    backup_id: str
    filename: str
    size_bytes: int
    size_formatted: str
    snapshot_sha256: str
    created_at_utc: str
    created_at_local: str | None
    row_counts: dict[str, int]


class BackupRestoreRequest(BaseModel):
    scope: Literal["settings", "full"] = "settings"


class BackupRestoreResponse(BaseModel):
    backup_id: str
    scope: str
    restored_tables: dict[str, int]
    recalculated_tasks: int


class AdminImportRequest(BaseModel):
    settings: dict[str, dict[str, Any]] | None = None
    meetings: list[dict[str, Any]] | None = None


class AdminImportResponse(BaseModel):
    settings_updated: int
    meetings_imported: int
    segments_imported: int
    tasks_imported: int
