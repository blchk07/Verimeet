import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TranscriptSegmentIn(BaseModel):
    segment_index: int = Field(ge=0)
    speaker_label: str | None = Field(default=None, max_length=64)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(ge=0)
    text: str = Field(min_length=1)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def check_interval(self) -> "TranscriptSegmentIn":
        if self.end_sec < self.start_sec:
            raise ValueError("end_sec must be greater than or equal to start_sec")
        return self


class TranscriptBatchRequest(BaseModel):
    segments: list[TranscriptSegmentIn] = Field(min_length=1)


class TranscriptSegmentUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1)
    speaker_label: str | None = Field(default=None, max_length=64)


class TranscriptSegmentResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    segment_index: int
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str
    confidence: float | None
    is_edited: bool
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TranscriptSearchHit(BaseModel):
    segment_id: uuid.UUID
    meeting_id: uuid.UUID
    meeting_title: str
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str
    rank: float


class SummaryItemIn(BaseModel):
    section_type: Literal["key_point", "decision", "open_question"]
    content: str = Field(min_length=1)
    start_sec: float = Field(ge=0)
    end_sec: float = Field(ge=0)
    model_name: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def check_interval(self) -> "SummaryItemIn":
        if self.end_sec < self.start_sec:
            raise ValueError("end_sec must be greater than or equal to start_sec")
        return self


class SummaryBatchRequest(BaseModel):
    items: list[SummaryItemIn] = Field(min_length=1)


class SummaryItemResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    section_type: str
    content: str
    start_sec: float
    end_sec: float
    timecode: str
    model_name: str | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ReindexResponse(BaseModel):
    meeting_id: uuid.UUID
    indexed_segments: int
    provider: str


class SemanticSearchHit(BaseModel):
    segment_id: uuid.UUID
    meeting_id: uuid.UUID
    meeting_title: str
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str
    cosine_similarity: float
    fts_rank: float
    combined_score: float


class RagAskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    meeting_id: uuid.UUID | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)


class RagCitation(BaseModel):
    segment_id: uuid.UUID
    meeting_id: uuid.UUID
    meeting_title: str
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str
    cosine_similarity: float


class RagAnswerResponse(BaseModel):
    question: str
    answer: str
    model_name: str
    grounded: bool
    retrieval_ms: float
    citations: list[RagCitation]
