import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.i18n import format_timecode
from app.db.session import get_db
from app.models.knowledge import TranscriptSegment
from app.models.user import User
from app.schemas.knowledge import (
    TranscriptBatchRequest,
    TranscriptSearchHit,
    TranscriptSegmentResponse,
    TranscriptSegmentUpdate,
)
from app.services import knowledge_service, meeting_service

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
