import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TaskCreate(BaseModel):
    assignee_id: uuid.UUID | None = None
    title: str = Field(min_length=1, max_length=255)
    description: str | None = None
    source_quote: str | None = None
    start_sec: float | None = Field(default=None, ge=0)
    end_sec: float | None = Field(default=None, ge=0)
    due_date: datetime | None = None
    semantic_importance: float | None = Field(default=None, ge=0.0, le=1.0)
    has_important_marker: bool = False
    priority_score: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def check_time_range(self) -> "TaskCreate":
        if self.start_sec is not None and self.end_sec is not None:
            if self.end_sec < self.start_sec:
                raise ValueError("end_sec must be greater than or equal to start_sec")
        return self


class TaskUpdate(BaseModel):
    assignee_id: uuid.UUID | None = None
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    status: Literal["pending_approval", "approved", "done"] | None = None
    due_date: datetime | None = None
    semantic_importance: float | None = Field(default=None, ge=0.0, le=1.0)
    has_important_marker: bool | None = None
    priority_score: float | None = Field(default=None, ge=0.0, le=1.0)


class TaskResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    assignee_id: uuid.UUID | None
    title: str
    description: str | None
    source_quote: str | None
    start_sec: float | None
    end_sec: float | None
    timecode: str | None
    status: str
    due_date: datetime | None
    semantic_importance: float | None
    has_important_marker: bool
    priority_score: float | None
    approved_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
