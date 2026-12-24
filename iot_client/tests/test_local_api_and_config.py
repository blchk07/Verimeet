"""Tests for Local API auth, config masking/export/import, i18n, Ukrainian collation, and simulator."""

import hashlib
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import ConfigStore
from app.local_api import build_runtime, create_local_app


def _make_client(tmp_path: Path):
    cfg_path = tmp_path / "device_config.json"
    store = ConfigStore(cfg_path, apply_env=False)
    store.update(
        {
            "data_dir": str(tmp_path / "iot_data"),
            "device_token": "super-secret-device-token-9876",
            "local_api_key": "local-test-key-1234",
            "chunk_duration_sec": 2,
        }
    )
    runtime = build_runtime(cfg_path, start_worker=False, apply_env=False)
    app = create_local_app(runtime, manage_lifecycle=False)
    return runtime, TestClient(app)


def test_local_api_auth_simulator_and_config_masking(tmp_path: Path) -> None:
    runtime, client = _make_client(tmp_path)
    headers = {"X-Local-Api-Key": "local-test-key-1234"}
    try:
        # Public endpoints work without key
        assert client.get("/local/health").status_code == 200
        sim = client.get("/simulator")
        assert sim.status_code == 200
        assert "VeriMeet IoT" in sim.text

        # Protected endpoints reject missing or wrong key with localized error
        denied_uk = client.get("/local/status", headers={"Accept-Language": "uk"})
        assert denied_uk.status_code == 401
        assert denied_uk.json()["error_code"] == "unauthorized_local"
        assert "ключ" in denied_uk.json()["detail"].lower()

        denied_en = client.get("/local/status", headers={"Accept-Language": "en"})
        assert denied_en.status_code == 401
        assert "key" in denied_en.json()["detail"].lower()

        # Secrets are masked in GET /local/config and export
        cfg = client.get("/local/config", headers=headers).json()
        assert cfg["has_device_token"] is True
        assert cfg["device_token"] == "****9876"
        assert cfg["local_api_key"] == "****1234"
        assert "super-secret" not in str(cfg)

        # Importing exported safe config preserves real secrets
        exported = client.get("/local/config/export", headers=headers).json()["config"]
        exported["vad_base_threshold"] = 0.035
        imp = client.post("/local/config/import", headers=headers, json={"config": exported})
        assert imp.status_code == 200
        assert imp.json()["vad_base_threshold"] == 0.035
        assert runtime.config_store.get().device_token == "super-secret-device-token-9876"

        # Validation rejects equal GPIO pins
        bad_pins = client.patch(
            "/local/config", headers=headers, json={"button_gpio_pin": 17, "led_gpio_pin": 17}
        )
        assert bad_pins.status_code == 422

        # Reset preserves device identity and tokens
        reset = client.post("/local/config/reset", headers=headers)
        assert reset.status_code == 200
        assert reset.json()["vad_base_threshold"] == 0.02
        assert runtime.config_store.get().device_token == "super-secret-device-token-9876"

        # Key rotation invalidates old key immediately
        new_key = client.post("/local/config/rotate-local-key", headers=headers).json()["local_api_key"]
        assert client.get("/local/status", headers=headers).status_code == 401
        assert client.get("/local/status", headers={"X-Local-Api-Key": new_key}).status_code == 200
    finally:
        runtime.close()


def test_i18n_units_ukrainian_collation_and_chunk_download(tmp_path: Path) -> None:
    runtime, client = _make_client(tmp_path)
    headers = {"X-Local-Api-Key": "local-test-key-1234"}
    try:
        # Imperial units formatting check
        client.patch(
            "/local/config",
            headers=headers,
            json={"unit_system": "imperial", "simulated_free_storage_mb": 2048, "locale": "en"},
        )
        status = client.get("/local/status", headers={**headers, "Accept-Language": "en"}).json()
        assert status["storage_free_formatted"] == "2.00 GiB"
        assert "ft" in status["recommended_mic_range"]
        assert status["localization"]["charset"] == "UTF-8"
        assert status["localization"]["text_direction"] == "ltr"

        # Record two sessions to verify Ukrainian alphabet collation (ґ < і) and WAV download
        r1 = client.post(
            "/local/session/start",
            headers=headers,
            json={"title": "Історія архітектури", "consent_confirmed": True, "consent_method": "android_app"},
        )
        assert r1.status_code == 200
        sid1 = r1.json()["local_session_id"]
        time.sleep(0.3)
        client.post("/local/session/stop", headers=headers)

        r2 = client.post(
            "/local/session/start",
            headers=headers,
            json={"title": "Ґрунтовний аналіз", "consent_confirmed": True, "consent_method": "android_app"},
        )
        assert r2.status_code == 200
        time.sleep(0.3)
        client.post("/local/session/stop", headers=headers)

        sessions = client.get(
            "/local/sessions",
            headers={**headers, "Accept-Language": "uk"},
            params={"sort_by": "title_asc"},
        ).json()
        assert [s["title"] for s in sessions] == ["Ґрунтовний аналіз", "Історія архітектури"]

        # Smartphone can pull recorded WAV chunk directly with SHA-256 header
        dl = client.get(f"/local/sessions/{sid1}/chunks/0/download", headers=headers)
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("audio/wav")
        assert dl.headers["X-Checksum-SHA256"] == hashlib.sha256(dl.content).hexdigest()
    finally:
        runtime.close()
