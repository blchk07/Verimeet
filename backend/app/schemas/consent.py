import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ConsentCreateRequest(BaseModel):
    consent_method: Literal["gpio_button", "android_app", "web_confirm"]
    led_on: bool
    participants: list[str] = Field(default_factory=list)
    first_chunk_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    consented_at: datetime | None = None


class ConsentResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    device_id: uuid.UUID | None
    confirmed_by_id: uuid.UUID | None
    consent_method: str
    led_on: bool
    participants: list[str]
    first_chunk_sha256: str | None
    consented_at: datetime

    model_config = ConfigDict(from_attributes=True)
