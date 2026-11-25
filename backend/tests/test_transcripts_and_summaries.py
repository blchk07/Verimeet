from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_transcript_edit_full_text_search_and_summary_interval_validation(
    client: TestClient,
) -> None:
    _, owner_token = register_and_login(client, email="tr_owner@nure.ua")
    _, outsider_token = register_and_login(
        client, email="tr_outsider@nure.ua", role="participant"
    )
    headers = {"Authorization": f"Bearer {owner_token}"}
    outsider_headers = {"Authorization": f"Bearer {outsider_token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": "Q4 Architecture Sync", "language": "uk"},
    ).json()
    meeting_id = meeting["id"]

    # Record consent and upload audio with duration 60.0s
    client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={"consent_method": "web_confirm", "led_on": True, "participants": ["Максим"]},
    )
    client.post(
        f"/api/v1/meetings/{meeting_id}/audio",
        headers=headers,
        data={"chunk_index": "0", "duration_sec": "60.0"},
        files={"file": ("sync.wav", b"RIFF1234WAVE", "audio/wav")},
    )

    # Save transcript segments
    saved = client.post(
        f"/api/v1/meetings/{meeting_id}/transcript",
        headers=headers,
        json={
            "segments": [
                {
                    "segment_index": 0,
                    "speaker_label": "Максим",
                    "start_sec": 12.0,
                    "end_sec": 18.5,
                    "text": "Потрібно налаштувати індекс pgvector до п'ятниці.",
                    "confidence": 0.94,
                },
                {
                    "segment_index": 1,
                    "speaker_label": "Олена",
                    "start_sec": 75.0,
                    "end_sec": 81.0,
                    "text": "Перевіримо інтеграцію з Raspberry Pi Zero.",
                    "confidence": 0.91,
                },
            ]
        },
    )
    assert saved.status_code == 201, saved.text
    segments = saved.json()
    assert segments[0]["timecode"] == "[00:12]"
    assert segments[1]["timecode"] == "[01:15]"
    assert segments[0]["is_edited"] is False

    # Edit segment 0
    edited = client.patch(
        f"/api/v1/meetings/{meeting_id}/transcript/{segments[0]['id']}",
        headers=headers,
        json={"text": "Потрібно налаштувати індекс pgvector та Alembic міграції."},
    )
    assert edited.status_code == 200
    assert edited.json()["is_edited"] is True

    # Full-text search returns [00:12] timecode for owner, but empty for outsider
    hits = client.get("/api/v1/search", headers=headers, params={"q": "pgvector"}).json()
    assert len(hits) == 1
    assert hits[0]["timecode"] == "[00:12]"
    assert hits[0]["meeting_id"] == meeting_id

    outsider_hits = client.get(
        "/api/v1/search", headers=outsider_headers, params={"q": "pgvector"}
    ).json()
    assert outsider_hits == []

    # Summary exceeding audio duration (60.0 + 1.5s tolerance) is rejected
    out_of_range = client.post(
        f"/api/v1/meetings/{meeting_id}/summary",
        headers=headers,
        json={
            "items": [
                {
                    "section_type": "decision",
                    "content": "Пізня теза поза межами аудіо",
                    "start_sec": 10.0,
                    "end_sec": 95.0,
                }
            ]
        },
    )
    assert out_of_range.status_code == 422
    assert out_of_range.json()["error_code"] == "summary_out_of_range"

    # Valid summary inside [0..60s] succeeds
    summary = client.post(
        f"/api/v1/meetings/{meeting_id}/summary",
        headers=headers,
        json={
            "items": [
                {
                    "section_type": "decision",
                    "content": "Налаштувати pgvector та Alembic міграції",
                    "start_sec": 12.0,
                    "end_sec": 18.5,
                    "model_name": "gemini-2.5-flash",
                }
            ]
        },
    )
    assert summary.status_code == 201, summary.text
    assert summary.json()[0]["timecode"] == "[00:12 - 00:18]"
