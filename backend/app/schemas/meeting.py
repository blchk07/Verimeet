import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MeetingCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    language: Literal["uk", "en"] = "uk"
    device_id: uuid.UUID | None = None
    started_at: datetime | None = None


class MeetingUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    language: Literal["uk", "en"] | None = None
    status: Literal["created", "recording", "uploaded", "transcribing", "processed", "failed"] | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None


class MeetingResponse(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    device_id: uuid.UUID | None
    local_session_id: str | None
    title: str
    description: str | None
    language: str
    status: str
    started_at: datetime | None
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ParticipantAddRequest(BaseModel):
    user_id: uuid.UUID
    access_level: Literal["editor", "viewer"] = "viewer"


class ParticipantResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    user_id: uuid.UUID
    access_level: str
    added_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PauseResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    paused_at: datetime
    resumed_at: datetime
    duration_sec: float

    model_config = ConfigDict(from_attributes=True)
