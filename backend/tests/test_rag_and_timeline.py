from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def test_semantic_search_rag_citations_and_rbac_isolation(client: TestClient) -> None:
    _, owner_token = register_and_login(client, email="rag_owner@nure.ua", locale="uk")
    _, stranger_token = register_and_login(
        client, email="stranger@nure.ua", role="participant", locale="uk"
    )
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    stranger_headers = {"Authorization": f"Bearer {stranger_token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=owner_headers,
        json={"title": "Архітектура безпеки IoT"},
    ).json()
    meeting_id = meeting["id"]

    save_tr = client.post(
        f"/api/v1/meetings/{meeting_id}/transcript",
        headers=owner_headers,
        json={
            "segments": [
                {
                    "segment_index": 0,
                    "speaker_label": "Максим",
                    "start_sec": 12.0,
                    "end_sec": 20.0,
                    "text": "Мікрофон на Raspberry Pi Zero 2 W вмикається тільки після LED індикації.",
                    "confidence": 0.96,
                },
                {
                    "segment_index": 1,
                    "speaker_label": "Олена",
                    "start_sec": 65.0,
                    "end_sec": 74.0,
                    "text": "Для шифрування передачі даних використовуємо HTTPS і сертифікати X.509.",
                    "confidence": 0.94,
                },
            ]
        },
    )
    assert save_tr.status_code == 201
    seg0_id = save_tr.json()[0]["id"]

    # Explicit reindex endpoint works
    reindex = client.post(f"/api/v1/meetings/{meeting_id}/reindex", headers=owner_headers)
    assert reindex.status_code == 200
    assert reindex.json()["indexed_segments"] == 2

    # Hybrid semantic search finds relevant segment with [MM:SS]
    sem = client.get(
        "/api/v1/search/semantic",
        headers=owner_headers,
        params={"q": "шифрування HTTPS сертифікати", "mode": "hybrid"},
    )
    assert sem.status_code == 200, sem.text
    hits = sem.json()
    assert len(hits) >= 1
    assert hits[0]["timecode"] == "[01:05]"
    assert hits[0]["cosine_similarity"] > 0.1

    # RAG QA returns grounded answer with verifiable [MM:SS] citation
    rag = client.post(
        "/api/v1/rag/ask",
        headers=owner_headers,
        json={"question": "Як працює шифрування передачі даних?"},
    )
    assert rag.status_code == 200, rag.text
    rag_json = rag.json()
    assert rag_json["grounded"] is True
    assert "[01:05]" in rag_json["answer"]
    assert len(rag_json["citations"]) >= 1

    # Stranger without meeting access sees zero results in semantic search & RAG
    stranger_sem = client.get(
        "/api/v1/search/semantic",
        headers=stranger_headers,
        params={"q": "шифрування HTTPS"},
    )
    assert stranger_sem.status_code == 200
    assert stranger_sem.json() == []

    # Unrelated segment with PostgreSQL ts_rank=1e-20 floor is excluded in hybrid mode
    strict_sem = client.get(
        "/api/v1/search/semantic",
        headers=owner_headers,
        params={"q": "шифрування HTTPS сертифікати", "mode": "hybrid", "min_similarity": 0.15},
    )
    assert strict_sem.status_code == 200
    strict_hits = strict_sem.json()
    assert len(strict_hits) == 1
    assert strict_hits[0]["timecode"] == "[01:05]"
    assert strict_hits[0]["fts_rank"] > 1e-6

    # Editing transcript segment updates its embedding automatically
    edit = client.patch(
        f"/api/v1/meetings/{meeting_id}/transcript/{seg0_id}",
        headers=owner_headers,
        json={"text": "Головне завдання на завтра — оновити firmware на Raspberry Pi."},
    )
    assert edit.status_code == 200
    assert edit.json()["is_edited"] is True
    updated_search = client.get(
        "/api/v1/search/semantic",
        headers=owner_headers,
        params={"q": "оновити firmware"},
    )
    assert updated_search.status_code == 200
    assert any(h["segment_id"] == seg0_id for h in updated_search.json())


def test_pause_aware_marker_offset_and_timeline_resync(client: TestClient) -> None:
    _, token = register_and_login(client, email="iot_owner@nure.ua")
    headers = {"Authorization": f"Bearer {token}"}

    dev = client.post(
        "/api/v1/devices",
        headers=headers,
        json={"name": "RPi Room 1", "hardware_id": "rpi-zero2w-timeline"},
    ).json()
    dev_headers = {"X-Device-Token": dev["device_token"]}

    t_start = datetime(2026, 12, 1, 14, 0, 0, tzinfo=timezone.utc)
    sess = client.post(
        "/api/v1/device/sessions",
        headers=dev_headers,
        json={
            "local_session_id": "sess-timeline-01",
            "title": "Проєктування дошки",
            "language": "uk",
            "started_at": t_start.isoformat(),
            "led_on": True,
            "consent_method": "gpio_button",
        },
    ).json()
    meeting_id = sess["meeting_id"]

    # Add transcript segment at [01:30]..[02:00]
    client.post(
        f"/api/v1/meetings/{meeting_id}/transcript",
        headers=headers,
        json={
            "segments": [
                {
                    "segment_index": 0,
                    "speaker_label": "Ігор",
                    "start_sec": 90.0,
                    "end_sec": 120.0,
                    "text": "На дошці зображено схему взаємодії мікросервісів.",
                }
            ]
        },
    )

    # Add marker WITHOUT offset_sec (initially raw t_event - t_start = 135s)
    event_time = t_start + timedelta(seconds=135)
    marker = client.post(
        f"/api/v1/meetings/{meeting_id}/markers",
        headers=headers,
        json={"event_time_utc": event_time.isoformat(), "label": "Схема архітектури"},
    )
    assert marker.status_code == 201, marker.text
    assert marker.json()["offset_sec"] == 135.0

    # Device finishes session with a 30s pause from +60s to +90s -> marker resyncs to 105s!
    finish = client.post(
        f"/api/v1/device/sessions/{meeting_id}/finish",
        headers=dev_headers,
        json={
            "ended_at": (t_start + timedelta(seconds=180)).isoformat(),
            "pauses": [
                {
                    "paused_at": (t_start + timedelta(seconds=60)).isoformat(),
                    "resumed_at": (t_start + timedelta(seconds=90)).isoformat(),
                }
            ],
        },
    )
    assert finish.status_code == 200

    timeline = client.get(f"/api/v1/meetings/{meeting_id}/timeline", headers=headers)
    assert timeline.status_code == 200, timeline.text
    tl_json = timeline.json()
    assert tl_json["total_pause_sec"] == 30.0
    assert len(tl_json["markers"]) == 1
    assert tl_json["markers"][0]["offset_sec"] == 105.0
    assert tl_json["markers"][0]["timecode"] == "[01:45]"
    assert tl_json["markers"][0]["matched_speaker"] == "Ігор"
