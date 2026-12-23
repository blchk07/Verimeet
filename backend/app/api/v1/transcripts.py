from typing import Literal
import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.i18n import format_timecode, resolve_locale
from app.db.session import get_db
from app.models.knowledge import TranscriptSegment
from app.models.user import User
from app.schemas.knowledge import (
    RagAnswerResponse,
    RagAskRequest,
    ReindexResponse,
    SemanticSearchHit,
    TranscriptBatchRequest,
    TranscriptSearchHit,
    TranscriptSegmentResponse,
    TranscriptSegmentUpdate,
)
from app.services import embedding_service, knowledge_service, meeting_service, rag_service

router = APIRouter(prefix="/meetings/{meeting_id}/transcript", tags=["transcripts"])
search_router = APIRouter(tags=["search"])


def _to_response(seg: TranscriptSegment) -> TranscriptSegmentResponse:
    return TranscriptSegmentResponse(
        id=seg.id,
        meeting_id=seg.meeting_id,
        segment_index=seg.segment_index,
        speaker_label=seg.speaker_label,
        start_sec=seg.start_sec,
        end_sec=seg.end_sec,
        timecode=format_timecode(seg.start_sec),
        text=seg.text,
        confidence=seg.confidence,
        is_edited=seg.is_edited,
        updated_at=seg.updated_at,
    )


@router.post(
    "",
    response_model=list[TranscriptSegmentResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Зберегти або замінити транскрипт",
)
def save_transcript(
    meeting_id: uuid.UUID,
    payload: TranscriptBatchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentResponse]:
    """Зберігає масив реплік із часовими мітками (замінює попередній транскрипт зустрічі)."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    segments = knowledge_service.replace_transcript_segments(db, meeting, payload.segments)
    return [_to_response(seg) for seg in segments]


@router.get("", response_model=list[TranscriptSegmentResponse], summary="Отримати транскрипт зустрічі")
def get_transcript(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentResponse]:
    """Повертає впорядковані репліки зустрічі з таймкодами [MM:SS]."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    segments = knowledge_service.list_transcript_segments(db, meeting_id)
    return [_to_response(seg) for seg in segments]


@router.patch("/{segment_id}", response_model=TranscriptSegmentResponse, summary="Відредагувати репліку транскрипту")
def edit_segment(
    meeting_id: uuid.UUID,
    segment_id: uuid.UUID,
    payload: TranscriptSegmentUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TranscriptSegmentResponse:
    """Дозволяє виправити текст або мовця та позначає репліку як is_edited=true."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    seg = knowledge_service.edit_transcript_segment(db, meeting_id, segment_id, payload)
    return _to_response(seg)


@search_router.get("/search", response_model=list[TranscriptSearchHit], summary="Повнотекстовий пошук по транскриптах")
def search_archive(
    q: str = Query(min_length=1, max_length=200, description="Пошуковий запит (ключове слово або фраза)."),
    limit: int = Query(default=20, ge=1, le=50, description="Максимум результатів."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSearchHit]:
    """Шукає збіги у доступних користувачу зустрічах через повнотекстовий індекс PostgreSQL."""
    return knowledge_service.search_transcripts(db, current_user, q, limit=limit)


@search_router.post(
    "/meetings/{meeting_id}/reindex",
    response_model=ReindexResponse,
    summary="Перебудувати векторний індекс (pgvector)",
)
def reindex_meeting_embeddings(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReindexResponse:
    """Перераховує 384-вимірні семантичні ембединги для всіх реплік зустрічі."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    provider = embedding_service.get_embedding_provider()
    count = embedding_service.index_meeting_segments(db, meeting_id, provider=provider)
    return ReindexResponse(
        meeting_id=meeting_id,
        indexed_segments=count,
        provider=provider.provider_name,
    )


@search_router.get(
    "/search/semantic",
    response_model=list[SemanticSearchHit],
    summary="Семантичний та гібридний пошук (ф. 2.3)",
)
def semantic_search_archive(
    q: str = Query(min_length=1, max_length=300, description="Запит за змістом (пошук за косинусною схожістю)."),
    meeting_id: uuid.UUID | None = Query(default=None, description="Необов’язково: фільтр за конкретною зустріччю."),
    mode: Literal["hybrid", "semantic"] = Query(default="hybrid", description="hybrid — поєднує векторний і повнотекстовий пошук; semantic — лише вектори pgvector."),
    limit: int = Query(default=10, ge=1, le=50, description="Максимум результатів."),
    min_similarity: float = Query(default=0.05, ge=-1.0, le=1.0, description="Мінімальний поріг косинусної схожості."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SemanticSearchHit]:
    """Шукає репліки за змістом у просторі ембедингів pgvector (формула 2.3)."""
    return rag_service.semantic_search(
        db,
        current_user,
        q,
        meeting_id=meeting_id,
        limit=limit,
        min_similarity=min_similarity,
        mode=mode,
    )


@search_router.post("/rag/ask", response_model=RagAnswerResponse, summary="Запитання до архіву зустрічей (RAG)")
def ask_rag_question(
    payload: RagAskRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RagAnswerResponse:
    """Формує відповідь за знайденими репліками з точними цитатами та таймкодами [MM:SS]."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=current_user.locale)
    return rag_service.ask_rag(
        db,
        current_user,
        payload.question,
        meeting_id=payload.meeting_id,
        top_k=payload.top_k,
        locale=locale,
    )
