# VeriMeet Backend

Серверна частина програмної системи «VeriMeet» (FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 + `pgvector` + Alembic).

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
   *(За потреби локального розпізнавання мовлення через `faster-whisper` додатково виконайте `pip install -r requirements-asr.txt`.)*

4. Виконайте міграції бази даних:
   ```powershell
   alembic upgrade head
   ```

5. Створіть обліковий запис адміністратора:
   ```powershell
   python -m app.cli seed-admin --email admin@nure.ua --password StrongAdminPass123!
   ```

6. Запустіть API-сервер:
   ```powershell
   uvicorn app.main:app --reload
   ```
   Документація Swagger UI доступна на `http://127.0.0.1:8000/docs`.

## Провайдери обробки (BR-5)

- **Векторні ембединги (`EMBEDDING_PROVIDER`)**: `local_tfidf` (за замовчуванням, 384-dim детермінована модель без ключів), `openai_compatible`, `gemini`.
- **Мовна модель (`LLM_PROVIDER`)**: `extractive` (за замовчуванням, локальний синтез із прив'язкою до таймкодів), `gemini`, `openai_compatible`, `ollama`.
- **Розпізнавання мовлення (`ASR_PROVIDER`)**: `faster_whisper` або `openai_compatible`.

## Демонстрація через Postman (Лабораторна робота №3)

1. Переконайтеся, що встановлено `faster-whisper` (`pip install -r requirements-asr.txt`), у `.env` задано `LLM_PROVIDER=gemini` (або `extractive`), створено адміністратора (`seed-admin`) і запущено сервер `uvicorn app.main:app --reload`.
2. Для завантаження в Postman у `storage/real_meeting.wav` підготовлено голосовий запис 16 кГц mono PCM (або за потреби згенеруйте синтетичний WAV командою `python -m app.cli make-sample-wav`).
3. Імпортуйте у Postman файл `docs/verimeet_lab3.postman_collection.json` (у налаштуваннях Postman **Settings → General → Working directory** вкажіть папку `backend`, або у запиті `02.6` виберіть `backend/storage/real_meeting.wav`).
4. Запускайте запити по черзі від `01.1` до `05.13` або через **Collection Runner** — усі токени, `UUID`, `backup_id` і `cert_id` підставляються автоматично.

## CLI-утиліти та перевірка

- Експорт специфікації OpenAPI 3.1:
  ```powershell
  python -m app.cli export-openapi --output docs/openapi.json
  ```
- Перевірка схеми Alembic:
  ```powershell
  alembic check
  ```
- Запуск тестів:
  ```powershell
  docker exec verimeet_db psql -U verimeet -d postgres -c "CREATE DATABASE verimeet_test;"
  pytest -v
  ```
