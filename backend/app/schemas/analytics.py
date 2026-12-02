import uuid

from pydantic import BaseModel


class SpeakerStats(BaseModel):
    speaker_label: str
    segments_count: int
    words_count: int
    speech_sec: float
    share_pct: float


class LocalizedAnalyticsInfo(BaseModel):
    locale: str
    timezone: str
    unit_system: str
    charset: str
    text_direction: str
    started_at_local: str | None
    ended_at_local: str | None
    recommended_mic_range: str
    total_audio_size_formatted: str


class MeetingAnalyticsResponse(BaseModel):
    meeting_id: uuid.UUID
    title: str
    status: str
    total_duration_sec: float
    active_speech_sec: float
    speech_ratio: float
    total_words: int
    words_per_minute: float
    decisions_count: int
    key_points_count: int
    open_questions_count: int
    decisions_per_hour: float
    tasks_total: int
    tasks_pending: int
    tasks_approved: int
    tasks_done: int
    approved_tasks_per_hour: float
    task_approval_rate: float
    avg_asr_confidence: float | None
    avg_rms_energy: float | None
    pauses_count: int
    total_pause_sec: float
    important_moments_count: int
    whiteboard_photos_count: int
    speaker_breakdown: list[SpeakerStats]
    localized: LocalizedAnalyticsInfo


class WorkspaceAnalyticsResponse(BaseModel):
    total_meetings: int
    processed_meetings: int
    total_duration_hours: float
    total_active_speech_hours: float
    total_decisions: int
    total_tasks: int
    approved_or_done_tasks: int
    overall_task_approval_rate: float
    avg_words_per_minute: float
