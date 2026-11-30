from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.db.base import utcnow
from app.models.knowledge import MeetingMarker, Task
from app.services import settings_service


@dataclass(frozen=True)
class PriorityBreakdown:
    """Mathematical breakdown of task priority S = w1*C + w2*U + w3*B (MF-5, formula 2.2)."""

    semantic_importance_c: float
    urgency_u: float
    days_until_due: float | None
    important_marker_b: float
    weights: tuple[float, float, float]
    priority_score: float


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def calculate_task_priority(
    *,
    semantic_importance: float | None,
    due_date: datetime | None,
    has_important_marker: bool,
    weights: tuple[float, float, float] = (0.4, 0.4, 0.2),
    now: datetime | None = None,
) -> PriorityBreakdown:
    """Compute S = w1*C + w2*U + w3*B where U = 1 / (1 + d), d >= 0."""
    w1, w2, w3 = weights
    c_val = 0.5 if semantic_importance is None else min(1.0, max(0.0, float(semantic_importance)))

    if due_date is not None:
        ref_now = _ensure_utc(now or utcnow())
        due_utc = _ensure_utc(due_date)
        days = max(0.0, (due_utc - ref_now).total_seconds() / 86400.0)
        u_val = 1.0 / (1.0 + days)
        days_out: float | None = round(days, 3)
    else:
        u_val = 0.0
        days_out = None

    b_val = 1.0 if has_important_marker else 0.0
    score = min(1.0, max(0.0, w1 * c_val + w2 * u_val + w3 * b_val))

    return PriorityBreakdown(
        semantic_importance_c=round(c_val, 4),
        urgency_u=round(u_val, 4),
        days_until_due=days_out,
        important_marker_b=b_val,
        weights=(round(w1, 4), round(w2, 4), round(w3, 4)),
        priority_score=round(score, 4),
    )


def has_nearby_important_marker(
    db: Session,
    meeting_id: uuid.UUID,
    start_sec: float | None,
    end_sec: float | None,
    *,
    proximity_sec: float | None = None,
) -> bool:
    """Return True if an important_moment marker lies within +-proximity_sec of task timestamps."""
    if start_sec is None:
        return False
    if proximity_sec is None:
        proximity_sec = float(settings_service.get_rag_config(db)["marker_proximity_sec"])

    window_start = max(0.0, float(start_sec) - proximity_sec)
    window_end = float(end_sec if end_sec is not None else start_sec) + proximity_sec
    match = db.scalar(
        select(MeetingMarker.id).where(
            MeetingMarker.meeting_id == meeting_id,
            MeetingMarker.marker_type == "important_moment",
            MeetingMarker.offset_sec >= window_start,
            MeetingMarker.offset_sec <= window_end,
        )
    )
    return match is not None


def recalculate_meeting_tasks(db: Session, meeting_id: uuid.UUID) -> list[Task]:
    """Recompute priority_score for all tasks in a meeting using current system weights."""
    weights = settings_service.get_priority_weights(db)
    proximity_sec = float(settings_service.get_rag_config(db)["marker_proximity_sec"])
    now = utcnow()
    tasks = list(db.scalars(select(Task).where(Task.meeting_id == meeting_id)))
    if not tasks:
        return []

    for task in tasks:
        if not task.has_important_marker and task.start_sec is not None:
            if has_nearby_important_marker(
                db, meeting_id, task.start_sec, task.end_sec, proximity_sec=proximity_sec
            ):
                task.has_important_marker = True
        breakdown = calculate_task_priority(
            semantic_importance=task.semantic_importance,
            due_date=task.due_date,
            has_important_marker=task.has_important_marker,
            weights=weights,
            now=now,
        )
        task.priority_score = breakdown.priority_score
        db.add(task)

    try:
        db.commit()
        for task in tasks:
            db.refresh(task)
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    return sorted(
        tasks,
        key=lambda t: (t.priority_score is None, -(t.priority_score or 0.0), t.created_at),
    )


def recalculate_all_tasks(db: Session) -> int:
    """Recompute priority_score across all tasks after admin changes priority_weights."""
    weights = settings_service.get_priority_weights(db)
    now = utcnow()
    tasks = list(db.scalars(select(Task)))
    if not tasks:
        return 0

    for task in tasks:
        breakdown = calculate_task_priority(
            semantic_importance=task.semantic_importance,
            due_date=task.due_date,
            has_important_marker=task.has_important_marker,
            weights=weights,
            now=now,
        )
        task.priority_score = breakdown.priority_score
        db.add(task)

    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    return len(tasks)
