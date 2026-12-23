import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.i18n import format_timecode
from app.db.session import get_db
from app.models.knowledge import Task
from app.models.user import User
from app.schemas.task import TaskCreate, TaskResponse, TaskUpdate
from app.services import meeting_service, priority_service, task_service

router = APIRouter(tags=["tasks"])


def _to_response(task: Task) -> TaskResponse:
    tc = format_timecode(task.start_sec) if task.start_sec is not None else None
    return TaskResponse(
        id=task.id,
        meeting_id=task.meeting_id,
        assignee_id=task.assignee_id,
        title=task.title,
        description=task.description,
        source_quote=task.source_quote,
        start_sec=task.start_sec,
        end_sec=task.end_sec,
        timecode=tc,
        status=task.status,
        due_date=task.due_date,
        semantic_importance=task.semantic_importance,
        has_important_marker=task.has_important_marker,
        priority_score=task.priority_score,
        approved_at=task.approved_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


@router.post(
    "/meetings/{meeting_id}/tasks",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Створити завдання вручну",
)
def create_task(
    meeting_id: uuid.UUID,
    payload: TaskCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TaskResponse:
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    task = task_service.create_task(db, meeting_id, payload)
    return _to_response(task)


@router.get("/meetings/{meeting_id}/tasks", response_model=list[TaskResponse], summary="Список завдань зустрічі")
def list_meeting_tasks(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TaskResponse]:
    meeting_service.get_meeting_checked(db, meeting_id, current_user)
    tasks = task_service.list_meeting_tasks(db, meeting_id)
    return [_to_response(t_row) for t_row in tasks]


@router.post(
    "/meetings/{meeting_id}/tasks/recalculate",
    response_model=list[TaskResponse],
    summary="Перерахувати пріоритет завдань (ф. 2.2)",
)
def recalculate_meeting_task_priorities(
    meeting_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TaskResponse]:
    """Перераховує індекс пріоритетності S = w1·C + w2·U + w3·B для всіх завдань зустрічі."""
    meeting_service.get_meeting_checked(db, meeting_id, current_user, require_edit=True)
    tasks = priority_service.recalculate_meeting_tasks(db, meeting_id)
    return [_to_response(t_row) for t_row in tasks]


@router.get("/tasks/my", response_model=list[TaskResponse], summary="Мої призначені завдання")
def list_my_tasks(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[TaskResponse]:
    """Повертає всі завдання, призначені на поточного користувача."""
    tasks = task_service.list_my_tasks(db, current_user)
    return [_to_response(t_row) for t_row in tasks]


@router.patch("/tasks/{task_id}", response_model=TaskResponse, summary="Оновити або призначити завдання")
def update_task(
    task_id: uuid.UUID,
    payload: TaskUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TaskResponse:
    task = task_service.get_task_checked(db, task_id, current_user, require_edit=True)
    updated = task_service.update_task(db, task, payload)
    return _to_response(updated)


@router.post("/tasks/{task_id}/approve", response_model=TaskResponse, summary="Погодити завдання (виконавцем)")
def approve_task(
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TaskResponse:
    """Явне підтвердження завдання призначеним виконавцем (перехід у статус approved)."""
    approved = task_service.approve_task(db, task_id, current_user)
    return _to_response(approved)


@router.post("/tasks/{task_id}/complete", response_model=TaskResponse, summary="Позначити завдання виконаним")
def complete_task(
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> TaskResponse:
    """Переводить погоджене завдання у статус completed."""
    completed = task_service.complete_task(db, task_id, current_user)
    return _to_response(completed)


@router.delete("/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Видалити завдання")
def delete_task(
    task_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    task = task_service.get_task_checked(db, task_id, current_user, require_edit=True)
    task_service.delete_task(db, task)
