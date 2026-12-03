from __future__ import annotations

import re
import time
import uuid
from typing import Literal

from sqlalchemy import distinct, func, or_, select
from sqlalchemy.orm import Session

from app.core.i18n import format_timecode, t
from app.models.knowledge import TranscriptSegment
from app.models.meeting import Meeting, MeetingParticipant
from app.models.user import User
from app.schemas.knowledge import (
    RagAnswerResponse,
    RagCitation,
    SemanticSearchHit,
)
from app.services import embedding_service, llm_service, meeting_service, settings_service

_TIMECODE_RE = re.compile(r"\[\d{2}:\d{2}\]")
# PostgreSQL ts_rank returns 1e-20 as a non-zero floor for non-matching rows.
_MIN_FTS_RANK = 1e-6


def semantic_search(
    db: Session,
    user: User,
    query: str,
    *,
    meeting_id: uuid.UUID | None = None,
    limit: int = 10,
    min_similarity: float = 0.05,
    mode: Literal["hybrid", "semantic"] = "hybrid",
) -> list[SemanticSearchHit]:
    """Search transcripts using pgvector HNSW cosine similarity and optional FTS hybrid ranking."""
    cleaned = query.strip()
    if not cleaned:
        return []

    if meeting_id is not None:
        meeting_service.get_meeting_checked(db, meeting_id, user)

    embedder = embedding_service.get_embedding_provider()
    q_vec = embedder.embed_texts([cleaned])[0]

    distance_expr = TranscriptSegment.embedding.cosine_distance(q_vec)
    ts_query = func.plainto_tsquery("simple", cleaned)
    fts_rank_expr = func.ts_rank(TranscriptSegment.search_vector, ts_query)

    stmt = (
        select(
            TranscriptSegment,
            Meeting.title,
            distance_expr.label("cosine_dist"),
            fts_rank_expr.label("fts_rank"),
        )
        .join(Meeting, Meeting.id == TranscriptSegment.meeting_id)
        .where(TranscriptSegment.embedding.is_not(None))
    )

    if meeting_id is not None:
        stmt = stmt.where(TranscriptSegment.meeting_id == meeting_id)
    elif user.role != "admin":
        shared_ids = select(distinct(MeetingParticipant.meeting_id)).where(
            MeetingParticipant.user_id == user.id
        )
        stmt = stmt.where(
            or_(Meeting.owner_id == user.id, Meeting.id.in_(shared_ids))
        )

    candidate_limit = max(limit * 4, 25)
    stmt = stmt.order_by(distance_expr.asc(), TranscriptSegment.start_sec.asc()).limit(
        candidate_limit
    )
    rows = db.execute(stmt).all()

    hits: list[SemanticSearchHit] = []
    for seg, meeting_title, _dist, fts_rank in rows:
        vec = [float(x) for x in seg.embedding] if seg.embedding is not None else []
        cos_sim = embedding_service.cosine_similarity(q_vec, vec)
        raw_fts = float(fts_rank or 0.0)
        fts_val = raw_fts if raw_fts > _MIN_FTS_RANK else 0.0
        if cos_sim < min_similarity and not (mode == "hybrid" and fts_val > 0.0):
            continue

        combined = (
            round(0.65 * max(0.0, cos_sim) + 0.35 * min(1.0, fts_val * 2.0), 6)
            if mode == "hybrid"
            else round(cos_sim, 6)
        )
        hits.append(
            SemanticSearchHit(
                segment_id=seg.id,
                meeting_id=seg.meeting_id,
                meeting_title=meeting_title,
                speaker_label=seg.speaker_label,
                start_sec=seg.start_sec,
                end_sec=seg.end_sec,
                timecode=format_timecode(seg.start_sec),
                text=seg.text,
                cosine_similarity=cos_sim,
                fts_rank=round(fts_val, 6),
                combined_score=combined,
            )
        )

    hits.sort(
        key=lambda h: (-h.combined_score, -h.cosine_similarity, h.start_sec),
    )
    return hits[:limit]


def ask_rag(
    db: Session,
    user: User,
    question: str,
    *,
    meeting_id: uuid.UUID | None = None,
    top_k: int | None = None,
    locale: str = "uk",
    provider: llm_service.LLMProvider | None = None,
) -> RagAnswerResponse:
    """Answer a question strictly grounded in retrieved transcript segments with [MM:SS] citations."""
    started = time.perf_counter()
    rag_cfg = settings_service.get_rag_config(db)
    effective_top_k = top_k if top_k is not None else int(rag_cfg["top_k"])
    min_sim = float(rag_cfg["min_similarity"])
    temperature = float(rag_cfg["llm_temperature"])

    hits = semantic_search(
        db,
        user,
        question,
        meeting_id=meeting_id,
        limit=effective_top_k,
        min_similarity=min_sim,
        mode="hybrid",
    )

    if not hits:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RagAnswerResponse(
            question=question,
            answer=t("rag_no_context", locale),
            model_name="none",
            grounded=True,
            retrieval_ms=elapsed_ms,
            citations=[],
        )

    contexts = [
        llm_service.RagContextItem(
            meeting_id=str(h.meeting_id),
            meeting_title=h.meeting_title,
            speaker_label=h.speaker_label,
            start_sec=h.start_sec,
            end_sec=h.end_sec,
            timecode=h.timecode,
            text=h.text,
            cosine_similarity=h.cosine_similarity,
        )
        for h in hits
    ]
    llm = provider or llm_service.get_llm_provider()
    answer = llm.answer_rag_question(
        question, contexts, locale=locale, temperature=temperature
    )

    valid_timecodes = {h.timecode for h in hits}
    cited_tokens = _TIMECODE_RE.findall(answer)
    grounded = bool(cited_tokens) and all(tok in valid_timecodes for tok in cited_tokens)

    citations = [
        RagCitation(
            segment_id=h.segment_id,
            meeting_id=h.meeting_id,
            meeting_title=h.meeting_title,
            speaker_label=h.speaker_label,
            start_sec=h.start_sec,
            end_sec=h.end_sec,
            timecode=h.timecode,
            text=h.text,
            cosine_similarity=h.cosine_similarity,
        )
        for h in hits
    ]
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

    return RagAnswerResponse(
        question=question,
        answer=answer,
        model_name=llm.model_name,
        grounded=grounded,
        retrieval_ms=elapsed_ms,
        citations=citations,
    )
