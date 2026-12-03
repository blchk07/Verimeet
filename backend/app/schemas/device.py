import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class IoTDeviceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    hardware_id: str = Field(min_length=3, max_length=100)
    firmware_version: str = Field(default="1.0.0", max_length=32)


class IoTDeviceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    firmware_version: str | None = Field(default=None, max_length=32)
    is_active: bool | None = None


class IoTDeviceResponse(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    hardware_id: str
    firmware_version: str
    storage_free_mb: int | None
    is_recording: bool
    is_active: bool
    last_seen_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class IoTDeviceCreatedResponse(IoTDeviceResponse):
    """Returned only once on device registration so the token can be provisioned onto the RPi."""

    device_token: str


class DeviceTokenRotateResponse(BaseModel):
    device_id: uuid.UUID
    hardware_id: str
    device_token: str


class DeviceHeartbeatRequest(BaseModel):
    storage_free_mb: int = Field(ge=0)
    is_recording: bool
    firmware_version: str | None = Field(default=None, max_length=32)


class DeviceSessionStartRequest(BaseModel):
    local_session_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    language: Literal["uk", "en"] = "uk"
    started_at: datetime
    led_on: bool
    consent_method: Literal["gpio_button", "android_app"] = "gpio_button"
    participants: list[str] = Field(default_factory=list)
    first_chunk_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    consented_at: datetime | None = None


class PauseIntervalIn(BaseModel):
    paused_at: datetime
    resumed_at: datetime

    @model_validator(mode="after")
    def validate_interval(self) -> "PauseIntervalIn":
        if self.resumed_at <= self.paused_at:
            raise ValueError("resumed_at must be strictly after paused_at")
        return self


class DeviceSessionFinishRequest(BaseModel):
    ended_at: datetime
    pauses: list[PauseIntervalIn] = Field(default_factory=list)


class DeviceSessionResponse(BaseModel):
    meeting_id: uuid.UUID
    consent_id: uuid.UUID
    local_session_id: str
    status: str
    started_at: datetime | None
    ended_at: datetime | None
    created: bool


class DeviceSessionFinishResponse(BaseModel):
    meeting_id: uuid.UUID
    status: str
    ended_at: datetime | None
    pauses_count: int = Field(ge=0)
