from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

import app.models  # noqa: F401
from app.api.deps import get_storage
from app.core.config import settings
from app.core.storage import LocalFileStorage
from app.db.base import Base
from app.db.session import get_db
from app.main import app

TABLES_TO_TRUNCATE = (
    "audit_log, meeting_markers, tasks, summary_items, transcript_segments, "
    "audio_files, recording_pauses, recording_consents, meeting_participants, "
    "meetings, iot_devices, users"
)


@pytest.fixture(scope="session")
def test_engine():
    engine = create_engine(settings.test_database_url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def db_session(test_engine) -> Generator[Session, None, None]:
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    with test_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {TABLES_TO_TRUNCATE} RESTART IDENTITY CASCADE"))
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def tmp_storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture()
def client(db_session: Session, tmp_storage: LocalFileStorage) -> Generator[TestClient, None, None]:
    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_get_storage() -> LocalFileStorage:
        return tmp_storage

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_storage] = override_get_storage
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def register_and_login(
    client: TestClient,
    *,
    email: str,
    password: str = "StrongPass123!",
    full_name: str = "Test User",
    role: str = "organizer",
    locale: str = "uk",
) -> tuple[dict, str]:
    """Helper to register a user and return (user_json, bearer_token)."""
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": full_name,
            "role": role,
            "locale": locale,
            "timezone": "Europe/Kyiv",
            "unit_system": "metric",
        },
    )
    assert reg.status_code == 201, reg.text
    login = client.post(
        "/api/v1/auth/login",
        data={"username": email, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return reg.json(), token
