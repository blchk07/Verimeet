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
