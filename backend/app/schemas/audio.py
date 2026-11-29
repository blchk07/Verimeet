import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AudioFileResponse(BaseModel):
    id: uuid.UUID
    meeting_id: uuid.UUID
    chunk_index: int
    original_filename: str
    mime_type: str
    file_size_bytes: int
    sha256_checksum: str
    duration_sec: float | None
    sample_rate_hz: int | None
    avg_rms_energy: float | None
    uploaded_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SpeechIntervalOut(BaseModel):
    start_sec: float
    end_sec: float
    timecode: str
    avg_rms: float


class AudioChunkVadResponse(BaseModel):
    audio_id: uuid.UUID
    chunk_index: int
    duration_sec: float
    sample_rate_hz: int
    channels: int
    frame_ms: int
    total_frames: int
    active_frames: int
    avg_rms_energy: float
    peak_rms_energy: float
    noise_floor_rms: float
    adaptive_threshold: float
    active_speech_sec: float
    silence_sec: float
    speech_ratio: float
    snr_db: float
    quality_status: str
    speech_intervals: list[SpeechIntervalOut]


class MeetingAudioAnalysisResponse(BaseModel):
    meeting_id: uuid.UUID
    chunks_analyzed: int
    total_duration_sec: float
    active_speech_sec: float
    silence_sec: float
    speech_ratio: float
    avg_rms_energy: float
    avg_snr_db: float
    quality_status: str
    chunks: list[AudioChunkVadResponse]
