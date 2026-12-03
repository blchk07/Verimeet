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


@router.post("", response_model=list[TranscriptSegmentResponse], status_code=status.HTTP_201_CREATED)
def save_transcript(
    meeting_id: uuid.UUID,
    payload: TranscriptBatchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentResponse]:
    """Save or replace time-stamped transcript segments for a meeting."""
    meeting = meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    segments = knowledge_service.replace_transcript_segments(db, meeting, payload.segments)
    return [_to_response(seg) for seg in segments]


@router.get("", response_model=list[TranscriptSegmentResponse])
def get_transcript(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentResponse]:
    """Retrieve ordered transcript segments with [MM:SS] timecodes."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    segments = knowledge_service.list_transcript_segments(db, meeting_id)
    return [_to_response(seg) for seg in segments]


@router.patch("/{segment_id}", response_model=TranscriptSegmentResponse)
def edit_segment(
    meeting_id: uuid.UUID,
    segment_id: uuid.UUID,
    payload: TranscriptSegmentUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TranscriptSegmentResponse:
    """Correct a transcript segment and mark is_edited=true."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    seg = knowledge_service.edit_transcript_segment(db, meeting_id, segment_id, payload)
    return _to_response(seg)


@search_router.get("/search", response_model=list[TranscriptSearchHit])
def search_archive(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TranscriptSearchHit]:
    """Search accessible meeting transcripts using PostgreSQL full-text search."""
    return knowledge_service.search_transcripts(db, current_user, q, limit=limit)


@search_router.post("/meetings/{meeting_id}/reindex", response_model=ReindexResponse)
def reindex_meeting_embeddings(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReindexResponse:
    """Recompute 384-dim semantic embeddings for all transcript segments of a meeting."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    provider = embedding_service.get_embedding_provider()
    count = embedding_service.index_meeting_segments(db, meeting_id, provider=provider)
    return ReindexResponse(
        meeting_id=meeting_id,
        indexed_segments=count,
        provider=provider.provider_name,
    )


@search_router.get("/search/semantic", response_model=list[SemanticSearchHit])
def semantic_search_archive(
    q: str = Query(min_length=1, max_length=300),
    meeting_id: uuid.UUID | None = Query(default=None),
    mode: Literal["hybrid", "semantic"] = Query(default="hybrid"),
    limit: int = Query(default=10, ge=1, le=50),
    min_similarity: float = Query(default=0.05, ge=-1.0, le=1.0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SemanticSearchHit]:
    """Semantic and hybrid pgvector search across accessible transcripts (MF-6)."""
    return rag_service.semantic_search(
        db,
        current_user,
        q,
        meeting_id=meeting_id,
        limit=limit,
        min_similarity=min_similarity,
        mode=mode,
    )


@search_router.post("/rag/ask", response_model=RagAnswerResponse)
def ask_rag_question(
    payload: RagAskRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RagAnswerResponse:
    """Answer a question over meeting archives with verifiable [MM:SS] citations (MF-6)."""
    locale = resolve_locale(request.headers.get("Accept-Language"), fallback=current_user.locale)
    return rag_service.ask_rag(
        db,
        current_user,
        payload.question,
        meeting_id=payload.meeting_id,
        top_k=payload.top_k,
        locale=locale,
    )
