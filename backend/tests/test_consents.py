from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_consent_requires_active_led_and_prevents_duplicates(client: TestClient) -> None:
    _, token = register_and_login(client, email="consent@nure.ua")
    headers = {"Authorization": f"Bearer {token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": "Consent Check Meeting"},
    )
    assert meeting.status_code == 201
    meeting_id = meeting.json()["id"]

    # Reject led_on=False (LE-1)
    bad = client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={"consent_method": "web_confirm", "led_on": False, "participants": ["Alice"]},
    )
    assert bad.status_code == 422
    assert bad.json()["error_code"] == "consent_led_required"

    # Accept led_on=True
    good = client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={
            "consent_method": "android_app",
            "led_on": True,
            "participants": ["Максим", "Ірина"],
        },
    )
    assert good.status_code == 201, good.text
    assert good.json()["led_on"] is True
    assert good.json()["participants"] == ["Максим", "Ірина"]

    # Duplicate consent returns 409 Conflict
    dup = client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={"consent_method": "web_confirm", "led_on": True, "participants": []},
    )
    assert dup.status_code == 409
    assert dup.json()["error_code"] == "consent_already_exists"

    # Fetch consent
    fetched = client.get(f"/api/v1/meetings/{meeting_id}/consent", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["id"] == good.json()["id"]
