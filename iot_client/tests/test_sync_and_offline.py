"""Tests for offline SQLite queueing and deterministic HTTPS/REST backend sync order."""

import time
from pathlib import Path

import httpx

from app.config import ConfigStore
from app.hardware import HardwareController
from app.recorder import MeetingRecorder
from app.storage_db import LocalQueueDB
from app.sync_client import BackendSyncClient


def _setup_offline_session(tmp_path: Path):
    data_dir = tmp_path / "iot_data"
    store = ConfigStore(data_dir / "device_config.json", apply_env=False)
    store.update(
        {
            "data_dir": str(data_dir),
            "server_url": "https://api.verimeet.local",
            "device_token": "dev-secret-token-1234",
            "offline_mode": True,
            "chunk_duration_sec": 2,
        }
    )
    hw = HardwareController(mode="simulated", button_pin=17, led_pin=27)
    db = LocalQueueDB(data_dir / "iot_queue.db")
    rec = MeetingRecorder(store, hw, db)

    sess = rec.start_session(
        title="Офлайн нарада",
        participants=["Максим", "Олена"],
        consent_confirmed=True,
        consent_method="android_app",
    )
    time.sleep(0.4)
    rec.pause_session()
    time.sleep(0.15)
    rec.resume_session()
    rec.add_important_moment("Критичне рішення")
    time.sleep(0.4)
    rec.stop_session()
    return store, hw, db, rec, sess["local_session_id"]


def test_offline_queue_syncs_in_deterministic_order(tmp_path: Path) -> None:
    store, hw, db, rec, sid = _setup_offline_session(tmp_path)
    calls: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.headers.get("X-Checksum-SHA256")))
        assert request.headers.get("X-Device-Token") == "dev-secret-token-1234"
        if request.url.path == "/api/v1/device/sessions":
            return httpx.Response(201, json={"meeting_id": "meet-uuid-001", "created": True})
        if request.url.path == "/api/v1/meetings/meet-uuid-001/audio":
            return httpx.Response(201, json={"id": "audio-1"})
        if request.url.path == "/api/v1/device/sessions/meet-uuid-001/finish":
            return httpx.Response(200, json={"meeting_id": "meet-uuid-001", "pauses_count": 1})
        if request.url.path == "/api/v1/meetings/meet-uuid-001/markers":
            return httpx.Response(201, json={"id": "marker-1"})
        if request.url.path == "/api/v1/device/heartbeat":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.verimeet.local")
    sync = BackendSyncClient(store, db, rec, http_client=http_client)
    try:
        # While offline, sync skips cleanly
        offline_res = sync.sync_once()
        assert offline_res["status"] == "offline"
        assert calls == []

        # Go online -> deterministic sync sequence: sessions -> audio -> finish -> markers
        store.update({"offline_mode": False})
        res = sync.sync_once()
        assert res["status"] == "ok"
        assert res["sessions_synced"] == 1
        assert res["chunks_uploaded"] >= 1
        assert res["markers_uploaded"] == 1

        paths = [c[1] for c in calls]
        assert paths[0] == "/api/v1/device/sessions"
        assert "/api/v1/meetings/meet-uuid-001/audio" in paths
        finish_idx = paths.index("/api/v1/device/sessions/meet-uuid-001/finish")
        marker_idx = paths.index("/api/v1/meetings/meet-uuid-001/markers")
        assert finish_idx < marker_idx
        # SHA-256 header sent on chunk upload
        audio_sha_headers = [c[2] for c in calls if c[1].endswith("/audio")]
        assert all(sha and len(sha) == 64 for sha in audio_sha_headers)

        assert db.get_session(sid)["state"] == "synced"  # type: ignore[index]
        assert db.queue_summary()["sessions_pending"] == 0
        assert sync.send_heartbeat() is True
    finally:
        http_client.close()
        hw.close()
        db.close()


def test_sync_handles_409_idempotency_and_401_auth_error(tmp_path: Path) -> None:
    store, hw, db, rec, sid = _setup_offline_session(tmp_path)
    store.update({"offline_mode": False})

    def conflict_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/device/sessions":
            return httpx.Response(200, json={"meeting_id": "meet-uuid-002", "created": False})
        if request.url.path.endswith("/audio"):
            return httpx.Response(409, json={"error_code": "audio_chunk_exists"})
        if request.url.path.endswith("/finish"):
            return httpx.Response(200, json={"meeting_id": "meet-uuid-002"})
        if request.url.path.endswith("/markers"):
            return httpx.Response(201, json={"id": "m-1"})
        return httpx.Response(404)

    http_ok = httpx.Client(transport=httpx.MockTransport(conflict_handler), base_url="https://api.verimeet.local")
    sync = BackendSyncClient(store, db, rec, http_client=http_ok)
    try:
        res = sync.sync_once()
        assert res["status"] == "ok"
        assert db.get_session(sid)["state"] == "synced"  # type: ignore[index]
    finally:
        http_ok.close()

    # Now verify 401 triggers auth_error and stops retry backoff spam
    sess2 = rec.start_session(title="Auth test", consent_confirmed=True)
    time.sleep(0.2)
    rec.stop_session()

    def unauth_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error_code": "invalid_device_token"})

    http_401 = httpx.Client(transport=httpx.MockTransport(unauth_handler), base_url="https://api.verimeet.local")
    sync_401 = BackendSyncClient(store, db, rec, http_client=http_401)
    try:
        res_401 = sync_401.sync_once()
        assert res_401["status"] == "auth_error"
        assert sync_401.sync_status == "auth_error"
        assert db.get_session(sess2["local_session_id"])["state"] == "completed"  # type: ignore[index]
    finally:
        http_401.close()
        hw.close()
        db.close()


def test_sync_exponential_backoff_on_server_503(tmp_path: Path) -> None:
    store, hw, db, rec, _sid = _setup_offline_session(tmp_path)
    store.update({"offline_mode": False, "sync_interval_sec": 5, "max_backoff_sec": 60})

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "Service unavailable"})

    http_503 = httpx.Client(transport=httpx.MockTransport(fail_handler), base_url="https://api.verimeet.local")
    sync = BackendSyncClient(store, db, rec, http_client=http_503)
    try:
        res1 = sync.sync_once()
        assert res1["status"] == "offline_backoff"
        assert sync.next_backoff_sec() == 10.0
        sync.sync_once()
        assert sync.next_backoff_sec() == 20.0
    finally:
        http_503.close()
        hw.close()
        db.close()


def test_provision_with_account_registers_and_re_pairs_existing(tmp_path: Path) -> None:
    data_dir = tmp_path / "iot_data"
    store = ConfigStore(data_dir / "device_config.json", apply_env=False)
    store.update({"data_dir": str(data_dir), "hardware_id": "rpi-pair-01", "device_token": ""})
    hw = HardwareController(mode="simulated", button_pin=17, led_pin=27)
    db = LocalQueueDB(data_dir / "iot_queue.db")
    rec = MeetingRecorder(store, hw, db)

    state = {"exists": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "jwt-temp"})
        if request.url.path == "/api/v1/devices" and request.method == "POST":
            assert request.headers.get("Authorization") == "Bearer jwt-temp"
            if not state["exists"]:
                state["exists"] = True
                return httpx.Response(201, json={"id": "dev-1", "device_token": "tok-first-1111"})
            return httpx.Response(409, json={"error_code": "device_exists"})
        if request.url.path == "/api/v1/devices" and request.method == "GET":
            return httpx.Response(200, json=[{"id": "dev-1", "hardware_id": "rpi-pair-01"}])
        if request.url.path == "/api/v1/devices/dev-1/rotate-token":
            return httpx.Response(200, json={"device_id": "dev-1", "device_token": "tok-rotated-2222"})
        if request.url.path == "/api/v1/device/heartbeat":
            assert request.headers.get("X-Device-Token") in ("tok-first-1111", "tok-rotated-2222")
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    http_client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8000")
    sync = BackendSyncClient(store, db, rec, http_client=http_client)
    try:
        # First pairing registers the device
        first = sync.provision_with_account("http://127.0.0.1:8000", "owner@nure.ua", "Pass1234!")
        assert first["device_id"] == "dev-1"
        assert first["rotated"] is False
        assert first["heartbeat_ok"] is True
        assert store.get().device_token == "tok-first-1111"

        # Second pairing handles 409 conflict by rotating token cleanly
        second = sync.provision_with_account("http://127.0.0.1:8000", "owner@nure.ua", "Pass1234!")
        assert second["rotated"] is True
        assert second["heartbeat_ok"] is True
        assert store.get().device_token == "tok-rotated-2222"
    finally:
        http_client.close()
        hw.close()
        db.close()
