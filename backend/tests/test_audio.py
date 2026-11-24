import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.storage import LocalFileStorage
from tests.conftest import register_and_login


def test_audio_upload_consent_sha256_range_stream_and_gdpr_cleanup(
    client: TestClient, tmp_storage: LocalFileStorage
) -> None:
    _, token = register_and_login(client, email="audio@nure.ua")
    headers = {"Authorization": f"Bearer {token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": "Audio Test Meeting"},
    ).json()
    meeting_id = meeting["id"]

    payload_bytes = b"RIFF0123456789WAVEfmt VERIMEET_TEST_AUDIO_STREAM_BYTES"
    valid_sha = hashlib.sha256(payload_bytes).hexdigest()

    # Uploading audio without consent is blocked (MF-1)
    no_consent = client.post(
        f"/api/v1/meetings/{meeting_id}/audio",
        headers=headers,
        files={"file": ("meeting.wav", payload_bytes, "audio/wav")},
    )
    assert no_consent.status_code == 403
    assert no_consent.json()["error_code"] == "consent_required"

    # Record valid consent with LED on
    consent = client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={"consent_method": "web_confirm", "led_on": True, "participants": ["Максим"]},
    )
    assert consent.status_code == 201

    # Mismatched SHA-256 must fail with 400 and leave no orphan file on disk
    bad_hash = client.post(
        f"/api/v1/meetings/{meeting_id}/audio",
        headers={**headers, "X-Checksum-SHA256": "0" * 64},
        files={"file": ("meeting.wav", payload_bytes, "audio/wav")},
    )
    assert bad_hash.status_code == 400
    assert bad_hash.json()["error_code"] == "checksum_mismatch"
    audio_dir = tmp_storage.base_dir / "audio" / meeting_id
    assert not audio_dir.exists() or list(audio_dir.iterdir()) == []

    # Valid upload with matching SHA-256 succeeds and updates consent first_chunk_sha256
    uploaded = client.post(
        f"/api/v1/meetings/{meeting_id}/audio",
        headers={**headers, "X-Checksum-SHA256": valid_sha},
        data={"chunk_index": "0", "duration_sec": "120.5", "sample_rate_hz": "16000", "avg_rms_energy": "0.08"},
        files={"file": ("meeting.wav", payload_bytes, "audio/wav")},
    )
    assert uploaded.status_code == 201, uploaded.text
    audio_id = uploaded.json()["id"]
    assert uploaded.json()["sha256_checksum"] == valid_sha
    assert uploaded.json()["file_size_bytes"] == len(payload_bytes)

    stored_files = list(audio_dir.iterdir())
    assert len(stored_files) == 1
    stored_path: Path = stored_files[0]

    # Consent now holds first_chunk_sha256
    consent_after = client.get(f"/api/v1/meetings/{meeting_id}/consent", headers=headers).json()
    assert consent_after["first_chunk_sha256"] == valid_sha

    # Stream partial range (HTTP 206 Partial Content)
    ranged = client.get(
        f"/api/v1/meetings/{meeting_id}/audio/{audio_id}/stream",
        headers={**headers, "Range": "bytes=0-15"},
    )
    assert ranged.status_code == 206
    assert ranged.content == payload_bytes[:16]

    # Full GDPR deletion removes both DB records and the file on disk
    deleted = client.delete(f"/api/v1/meetings/{meeting_id}", headers=headers)
    assert deleted.status_code == 204
    assert not stored_path.exists()
