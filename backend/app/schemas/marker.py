import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class MarkerCreate(BaseModel):
    event_time_utc: datetime = Field(description="Фактичний час створення мітки у форматі UTC.")
    offset_sec: float | None = Field(
        default=None,
        ge=0,
        description="Необов’язкове зміщення в секундах; якщо не передано, сервер сам рахує його за формулою 2.4 з відніманням пауз.",
    )
    label: str | None = Field(default=None, max_length=255, description="Короткий підпис важливого моменту (наприклад, «Узгодили бюджет»).")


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


class TimelinePauseEntry(BaseModel):
    id: uuid.UUID
    paused_at: datetime
    resumed_at: datetime
    duration_sec: float


class TimelineMarkerEntry(BaseModel):
    id: uuid.UUID
    marker_type: str
    event_time_utc: datetime
    offset_sec: float
    timecode: str
    label: str | None
    has_photo: bool
    photo_sha256: str | None
    matched_segment_id: uuid.UUID | None
    matched_segment_timecode: str | None
    matched_speaker: str | None
    matched_segment_text: str | None


class TimelineSegmentEntry(BaseModel):
    id: uuid.UUID
    segment_index: int
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str


class MeetingTimelineResponse(BaseModel):
    meeting_id: uuid.UUID
    started_at: datetime | None
    ended_at: datetime | None
    total_pause_sec: float
    pauses: list[TimelinePauseEntry]
    markers: list[TimelineMarkerEntry]
    segments: list[TimelineSegmentEntry]
