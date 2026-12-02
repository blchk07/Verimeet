import uuid

from pydantic import BaseModel


class MeetingProcessRequest(BaseModel):
    run_asr: bool = True
    overwrite_transcript: bool = False
    generate_summary: bool = True
    extract_tasks: bool = True
    reindex_embeddings: bool = True


class MeetingProcessResponse(BaseModel):
    meeting_id: uuid.UUID
    status: str
    asr_provider: str | None
    llm_model: str | None
    vad_chunks_analyzed: int
    transcript_segments_count: int
    summary_items_created: int
    tasks_created: int
    markers_synced: int
