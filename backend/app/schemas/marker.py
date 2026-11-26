import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class MarkerCreate(BaseModel):
    event_time_utc: datetime
    offset_sec: float = Field(ge=0)
    label: str | None = Field(default=None, max_length=255)


class MarkerResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    created_by_id: uuid.UUID | None
    marker_type: str
    event_time_utc: datetime
    offset_sec: float
    timecode: str
    label: str | None
    photo_sha256: str | None
    has_photo: bool
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
