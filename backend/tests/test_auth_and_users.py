from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_health_endpoint(client: TestClient) -> None:
    response = client.get(
        "/api/v1/health",
        headers={"Origin": "https://example.com"},
    )
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}
    assert response.headers.get("access-control-allow-origin") == "*"
    assert response.headers.get("access-control-allow-credentials") != "true"


def test_register_login_and_profile_i18n_update(client: TestClient) -> None:
    user_data, token = register_and_login(
        client,
        email="maksym@nure.ua",
        full_name="Максим Бєлей",
        role="organizer",
    )
    assert user_data["locale"] == "uk"
    assert user_data["unit_system"] == "metric"

    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "maksym@nure.ua"

    updated = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"locale": "en", "timezone": "America/New_York", "unit_system": "imperial"},
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["locale"] == "en"
    assert body["timezone"] == "America/New_York"
    assert body["unit_system"] == "imperial"

    users_list = client.get("/api/v1/users", headers=headers)
    assert users_list.status_code == 200
    assert len(users_list.json()) == 1

    _, participant_token = register_and_login(
        client,
        email="member@nure.ua",
        full_name="Учасник Тест",
        role="participant",
    )
    denied_users = client.get(
        "/api/v1/users",
        headers={"Authorization": f"Bearer {participant_token}"},
    )
    assert denied_users.status_code == 403


def test_bilingual_error_messages_and_duplicate_email(client: TestClient) -> None:
    register_and_login(client, email="dup@nure.ua")

    dup_uk = client.post(
        "/api/v1/auth/register",
        headers={"Accept-Language": "uk"},
        json={
            "email": "dup@nure.ua",
            "password": "StrongPass123!",
            "full_name": "Duplicate",
        },
    )
    assert dup_uk.status_code == 409
    assert dup_uk.json()["error_code"] == "email_exists"
    assert "вже існує" in dup_uk.json()["detail"]

    dup_en = client.post(
        "/api/v1/auth/register",
        headers={"Accept-Language": "en-US,en;q=0.9"},
        json={
            "email": "dup@nure.ua",
            "password": "StrongPass123!",
            "full_name": "Duplicate",
        },
    )
    assert dup_en.status_code == 409
    assert dup_en.json()["error_code"] == "email_exists"
    assert "already exists" in dup_en.json()["detail"]


def test_invalid_login_and_timezone_validation(client: TestClient) -> None:
    bad_login = client.post(
        "/api/v1/auth/login",
        headers={"Accept-Language": "en"},
        data={"username": "nobody@nure.ua", "password": "wrong"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["error_code"] == "invalid_credentials"

    bad_tz = client.post(
        "/api/v1/auth/register",
        json={
            "email": "tz@nure.ua",
            "password": "StrongPass123!",
            "full_name": "Bad TZ",
            "timezone": "Mars/Olympus",
        },
    )
    assert bad_tz.status_code == 422
