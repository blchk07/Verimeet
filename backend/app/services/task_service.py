import uuid

from sqlalchemy import select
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
from app.models.system import AuditLog
from app.models.user import User
from app.schemas.task import TaskCreate, TaskUpdate
from app.services import meeting_service


def _ensure_assignee_exists(db: Session, assignee_id: uuid.UUID | None) -> None:
    if assignee_id is not None and db.get(User, assignee_id) is None:
        raise NotFoundError("user_not_found")


def create_task(db: Session, meeting_id: uuid.UUID, data: TaskCreate) -> Task:
    """Create a pending_approval task linked to a meeting quote and timestamp."""
    _ensure_assignee_exists(db, data.assignee_id)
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
        has_important_marker=data.has_important_marker,
        priority_score=data.priority_score,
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
    """List tasks assigned to the current user ordered by priority and due date."""
    stmt = (
        select(Task)
        .where(Task.assignee_id == user.id)
        .order_by(
            Task.priority_score.desc().nulls_last(),
            Task.due_date.asc().nulls_last(),
            Task.created_at.desc(),
        )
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
        return task
    meeting_service.get_meeting_checked(db, task.meeting_id, user, require_edit=require_edit)
    return task


def update_task(db: Session, task: Task, data: TaskUpdate) -> Task:
    """Update editable task attributes; reassigning resets approval status."""
    updates = data.model_dump(exclude_unset=True)
    if "assignee_id" in updates:
        new_assignee = updates["assignee_id"]
        _ensure_assignee_exists(db, new_assignee)
        if new_assignee != task.assignee_id:
            task.status = "pending_approval"
            task.approved_at = None
    for field, value in updates.items():
        if field == "title" and isinstance(value, str):
            value = value.strip()
        setattr(task, field, value)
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
    if task.assignee_id != user.id:
        meeting_service.get_meeting_checked(db, task.meeting_id, user, require_edit=True)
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
    """Explicitly approve a task; allowed only for the assigned user (MF-5 / CN-5)."""
    task = db.get(Task, task_id)
    if task is None:
        raise NotFoundError("task_not_found")
    if task.assignee_id != user.id:
        raise ForbiddenError("task_approve_assignee_only")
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
