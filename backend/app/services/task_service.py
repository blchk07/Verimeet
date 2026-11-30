import uuid

from sqlalchemy import distinct, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from app.db.base import utcnow
from app.models.knowledge import Task
from app.models.meeting import Meeting, MeetingParticipant
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.task import TaskCreate, TaskUpdate
from app.services import meeting_service, priority_service, settings_service


def _ensure_assignee_has_meeting_access(
    db: Session, meeting_id: uuid.UUID, assignee_id: uuid.UUID | None
) -> None:
    if assignee_id is None:
        return
    assignee = db.get(User, assignee_id)
    if assignee is None:
        raise NotFoundError("user_not_found")
    if assignee.role == "admin":
        return
    meeting = db.get(Meeting, meeting_id)
    if meeting is not None and meeting.owner_id == assignee_id:
        return
    participant = db.scalar(
        select(MeetingParticipant).where(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.user_id == assignee_id,
        )
    )
    if participant is None:
        raise UnprocessableError("task_assignee_not_participant")


def create_task(db: Session, meeting_id: uuid.UUID, data: TaskCreate) -> Task:
    """Create a pending_approval task linked to a meeting quote, timestamp, and priority S."""
    _ensure_assignee_has_meeting_access(db, meeting_id, data.assignee_id)
    has_marker = data.has_important_marker
    if not has_marker and data.start_sec is not None:
        has_marker = priority_service.has_nearby_important_marker(
            db, meeting_id, data.start_sec, data.end_sec
        )

    priority_score = data.priority_score
    if priority_score is None:
        weights = settings_service.get_priority_weights(db)
        priority_score = priority_service.calculate_task_priority(
            semantic_importance=data.semantic_importance,
            due_date=data.due_date,
            has_important_marker=has_marker,
            weights=weights,
        ).priority_score

    task = Task(
        meeting_id=meeting_id,
        assignee_id=data.assignee_id,
        title=data.title.strip(),
        description=data.description,
        source_quote=data.source_quote,
        start_sec=data.start_sec,
        end_sec=data.end_sec,
        status="pending_approval",
        due_date=data.due_date,
        semantic_importance=data.semantic_importance,
        has_important_marker=has_marker,
        priority_score=priority_score,
    )
    try:
        db.add(task)
        db.commit()
        db.refresh(task)
        return task
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def list_meeting_tasks(db: Session, meeting_id: uuid.UUID) -> list[Task]:
    """List tasks for a meeting ordered by priority score descending."""
    stmt = (
        select(Task)
        .where(Task.meeting_id == meeting_id)
        .order_by(Task.priority_score.desc().nulls_last(), Task.created_at.asc())
    )
    return list(db.scalars(stmt))


def list_my_tasks(db: Session, user: User) -> list[Task]:
    """List tasks assigned to the current user in meetings they still have access to."""
    stmt = (
        select(Task)
        .join(Meeting, Meeting.id == Task.meeting_id)
        .where(Task.assignee_id == user.id)
    )
    if user.role != "admin":
        shared_ids = select(distinct(MeetingParticipant.meeting_id)).where(
            MeetingParticipant.user_id == user.id
        )
        stmt = stmt.where(
            or_(Meeting.owner_id == user.id, Meeting.id.in_(shared_ids))
        )
    stmt = stmt.order_by(
        Task.priority_score.desc().nulls_last(),
        Task.due_date.asc().nulls_last(),
        Task.created_at.desc(),
    )
    return list(db.scalars(stmt))


def get_task_checked(
    db: Session, task_id: uuid.UUID, user: User, *, require_edit: bool = False
) -> Task:
    """Fetch task and check meeting permissions (or assignee read/status access)."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("task_not_found")
    if not require_edit and task.assignee_id == user.id:
        meeting_service.get_meeting_checked(db, task.meeting_id, user)
        return task
    meeting_service.get_meeting_checked(db, task.meeting_id, user, require_edit=require_edit)
    return task


def update_task(db: Session, task: Task, data: TaskUpdate) -> Task:
    """Update editable task attributes; reassigning resets approval status and recalculates S."""
    updates = data.model_dump(exclude_unset=True)
    if "assignee_id" in updates:
        new_assignee = updates["assignee_id"]
        _ensure_assignee_has_meeting_access(db, task.meeting_id, new_assignee)
        if new_assignee != task.assignee_id:
            task.status = "pending_approval"
            task.approved_at = None
    for field, value in updates.items():
        if field == "title" and isinstance(value, str):
            value = value.strip()
        setattr(task, field, value)

    if "priority_score" not in updates and any(
        key in updates for key in ("due_date", "semantic_importance", "has_important_marker")
    ):
        weights = settings_service.get_priority_weights(db)
        task.priority_score = priority_service.calculate_task_priority(
            semantic_importance=task.semantic_importance,
            due_date=task.due_date,
            has_important_marker=task.has_important_marker,
            weights=weights,
        ).priority_score

    try:
        db.add(task)
        db.commit()
        db.refresh(task)
        return task
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def complete_task(db: Session, task_id: uuid.UUID, user: User) -> Task:
    """Mark an approved task as done (only after assignee approval)."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("task_not_found")
    meeting_service.get_meeting_checked(
        db, task.meeting_id, user, require_edit=(task.assignee_id != user.id)
    )
    if task.status == "pending_approval":
        raise UnprocessableError("task_must_be_approved_first")
    if task.status == "done":
        raise ConflictError("task_already_processed")

    task.status = "done"
    try:
        db.add(task)
        db.commit()
        db.refresh(task)
        return task
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def approve_task(db: Session, task_id: uuid.UUID, user: User) -> Task:
    """Explicitly approve a task; allowed only for the assigned meeting participant (MF-5 / CN-5)."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("task_not_found")
    if task.assignee_id != user.id:
        raise ForbiddenError("task_approve_assignee_only")
    meeting_service.get_meeting_checked(db, task.meeting_id, user)
    if task.status != "pending_approval":
        raise ConflictError("task_already_processed")

    task.status = "approved"
    task.approved_at = utcnow()
    try:
        db.add(task)
        db.add(
            AuditLog(
                user_id=user.id,
                action="task.approve",
                entity_type="task",
                entity_id=task.id,
                details={"meeting_id": str(task.meeting_id)},
            )
        )
        db.commit()
        db.refresh(task)
        return task
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc


def delete_task(db: Session, task: Task) -> None:
    """Delete a task from a meeting."""
    try:
        db.delete(task)
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc
