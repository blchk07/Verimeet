import hashlib
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_device_registration_heartbeat_and_offline_session_idempotency(client: TestClient) -> None:
    _, owner_token = register_and_login(client, email="owner@nure.ua")
    _, other_token = register_and_login(client, email="other@nure.ua", role="participant")

    # Participant cannot register an IoT device (organizer/admin only)
    denied_reg = client.post(
        "/api/v1/devices",
        headers={"Authorization": f"Bearer {other_token}"},
        json={
            "name": "Unauthorized RPi",
            "hardware_id": "rpi-z2w-999",
            "firmware_version": "1.0.0",
        },
    )
    assert denied_reg.status_code == 403

    auth_headers = {"Authorization": f"Bearer {owner_token}"}
    reg = client.post(
        "/api/v1/devices",
        headers=auth_headers,
        json={
            "name": "RPi Zero 2 W #1",
            "hardware_id": "rpi-z2w-001",
            "firmware_version": "1.0.0",
        },
    )
    assert reg.status_code == 201, reg.text
    device_data = reg.json()
    device_token = device_data["device_token"]
    device_id = device_data["id"]

    # Another user cannot view or modify someone else's device
    forbidden = client.get(
        f"/api/v1/devices/{device_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert forbidden.status_code == 403

    # Heartbeat with X-Device-Token updates storage_free_mb and recording state
    dev_headers = {"X-Device-Token": device_token}
    hb = client.post(
        "/api/v1/device/heartbeat",
        headers=dev_headers,
        json={"storage_free_mb": 12450, "is_recording": False, "firmware_version": "1.0.1"},
    )
    assert hb.status_code == 200
    assert hb.json()["storage_free_mb"] == 12450
    assert hb.json()["firmware_version"] == "1.0.1"
    assert hb.json()["last_seen_at"] is not None

    # Starting a session with led_on=False is strictly forbidden (LE-1)
    started_at = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)
    rejected = client.post(
        "/api/v1/device/sessions",
        headers=dev_headers,
        json={
            "local_session_id": "offline-001",
            "title": "Hidden attempt",
            "started_at": started_at.isoformat(),
            "led_on": False,
        },
    )
    assert rejected.status_code == 422
    assert rejected.json()["error_code"] == "consent_led_required"

    # Valid offline session start
    first_sha = hashlib.sha256(b"first-chunk-bytes").hexdigest()
    session_payload = {
        "local_session_id": "offline-001",
        "title": "Sprint Planning",
        "language": "uk",
        "started_at": started_at.isoformat(),
        "led_on": True,
        "consent_method": "gpio_button",
        "participants": ["Максим", "Олена"],
        "first_chunk_sha256": first_sha,
    }
    first_start = client.post("/api/v1/device/sessions", headers=dev_headers, json=session_payload)
    assert first_start.status_code == 201, first_start.text
    assert first_start.json()["created"] is True
    meeting_id = first_start.json()["meeting_id"]

    # Re-sending the same local_session_id returns existing meeting idempotently
    retry_start = client.post("/api/v1/device/sessions", headers=dev_headers, json=session_payload)
    assert retry_start.status_code == 200
    assert retry_start.json()["created"] is False
    assert retry_start.json()["meeting_id"] == meeting_id

    # Finish session with pause interval for formula 2.4
    finish = client.post(
        f"/api/v1/device/sessions/{meeting_id}/finish",
        headers=dev_headers,
        json={
            "ended_at": (started_at + timedelta(minutes=30)).isoformat(),
            "pauses": [
                {
                    "paused_at": (started_at + timedelta(minutes=10)).isoformat(),
                    "resumed_at": (started_at + timedelta(minutes=12)).isoformat(),
                }
            ],
        },
    )
    assert finish.status_code == 200, finish.text
    finish_body = finish.json()
    assert finish_body["meeting_id"] == meeting_id
    assert finish_body["status"] == "created"
    assert finish_body["ended_at"] is not None
    assert finish_body["pauses_count"] == 1

    # Owner can inspect saved pause intervals for timeline synchronization
    pauses = client.get(f"/api/v1/meetings/{meeting_id}/pauses", headers=auth_headers)
    assert pauses.status_code == 200
    assert len(pauses.json()) == 1
    assert pauses.json()[0]["duration_sec"] == 120.0
