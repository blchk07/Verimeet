from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health", summary="Перевірка стану сервера")
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    """Перевіряє доступність API та з’єднання з базою даних PostgreSQL."""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "database": "connected"}
