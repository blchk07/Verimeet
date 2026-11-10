# VeriMeet Backend

Серверна частина програмної системи «VeriMeet» (FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + pgvector + Alembic).

## Швидкий старт

1. Скопіюйте змінні середовища:
   ```powershell
   copy .env.example .env
   ```

2. Запустіть PostgreSQL із розширенням `pgvector`:
   ```powershell
   docker compose up -d
   ```

3. Створіть віртуальне середовище та встановіть залежності:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

4. Виконайте міграції бази даних:
   ```powershell
   alembic upgrade head
   ```

5. Запустіть API-сервер:
   ```powershell
   uvicorn app.main:app --reload
   ```
   Документація Swagger UI доступна на `http://127.0.0.1:8000/docs`.

## Запуск тестів

Створіть тестову БД та запустіть `pytest`:
```powershell
docker exec verimeet_db psql -U verimeet -d postgres -c "CREATE DATABASE verimeet_test;"
pytest -v
```
