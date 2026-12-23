import uuid

from pydantic import BaseModel, Field


class MeetingProcessRequest(BaseModel):
    run_asr: bool = Field(
        default=True,
        description="Запускати розпізнавання мовлення (ASR / faster-whisper) з аудіо. Поставте false, якщо транскрипт уже є і потрібно лише перерахувати підсумок/задачі.",
    )
    overwrite_transcript: bool = Field(
        default=False,
        description="Якщо true — перезаписати наявні репліки транскрипту новим результатом ASR.",
    )
    generate_summary: bool = Field(
        default=True,
        description="Згенерувати структурований підсумок зустрічі з таймкодами (через налаштований LLM).",
    )
    extract_tasks: bool = Field(
        default=True,
        description="Витягнути задачі/доручення з тексту й розрахувати їхній пріоритет за формулою 2.2 (з урахуванням міток).",
    )
    reindex_embeddings: bool = Field(
        default=True,
        description="Перебудувати векторні ембединги (pgvector) для семантичного пошуку та RAG-відповідей.",
    )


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
