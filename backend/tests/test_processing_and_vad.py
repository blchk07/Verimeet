import hashlib
import io
import math
import time
import wave

import httpx
import numpy as np
from fastapi.testclient import TestClient

from app.core.exceptions import AppError
from app.services.asr_service import TranscribedSegment
from app.services import llm_service, processing_service
from tests.conftest import register_and_login


def _make_wav_bytes(duration_sec: float = 4.0, sample_rate: int = 16000) -> bytes:
    half = int(duration_sec * sample_rate / 2)
    silence = np.zeros(half // 2, dtype=np.int16)
    t = np.linspace(0.0, duration_sec / 2.0, half, endpoint=False)
    tone = (0.4 * 32767.0 * np.sin(2.0 * math.pi * 440.0 * t)).astype(np.int16)
    samples = np.concatenate([silence, tone, silence])

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


class _StubAsrProvider:
    provider_name = "stub_whisper"

    def transcribe_chunks(self, chunks, language: str = "uk") -> list[TranscribedSegment]:
        return [
            TranscribedSegment(
                start_sec=0.5,
                end_sec=1.5,
                text="Ми вирішили використовувати PostgreSQL та pgvector для пошуку.",
                confidence=0.95,
                speaker_label="Олег",
            ),
            TranscribedSegment(
                start_sec=1.6,
                end_sec=2.8,
                text="Мені потрібно підготувати перевірку SHA-256 до п'ятниці.",
                confidence=0.92,
                speaker_label="Анна",
            ),
            TranscribedSegment(
                start_sec=2.9,
                end_sec=3.7,
                text="Чи потрібно додавати додаткове тестування на Raspberry Pi?",
                confidence=0.89,
                speaker_label="Олег",
            ),
        ]


def test_wav_auto_metadata_vad_analyze_pipeline_and_analytics(
    client: TestClient, monkeypatch
) -> None:
    _, token = register_and_login(client, email="lead@nure.ua", locale="uk")
    headers = {"Authorization": f"Bearer {token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": "Синхронізація бекенду", "language": "uk"},
    ).json()
    meeting_id = meeting["id"]

    wav_bytes = _make_wav_bytes(duration_sec=4.0)
    sha256 = hashlib.sha256(wav_bytes).hexdigest()

    # Pipeline cannot run before explicit recording consent (MF-1)
    no_consent = client.post(
        f"/api/v1/meetings/{meeting_id}/consent",
        headers=headers,
        json={"consent_method": "web_confirm", "led_on": True, "participants": ["Олег", "Анна"]},
    )
    assert no_consent.status_code == 201

    # Upload WAV without manual duration/sample_rate/rms -> auto-extracted from WAV
    upload = client.post(
        f"/api/v1/meetings/{meeting_id}/audio",
        headers={**headers, "X-Checksum-SHA256": sha256},
        data={"chunk_index": "0"},
        files={"file": ("meeting_chunk_0.wav", wav_bytes, "audio/wav")},
    )
    assert upload.status_code == 201, upload.text
    uploaded_json = upload.json()
    assert uploaded_json["duration_sec"] == 4.0
    assert uploaded_json["sample_rate_hz"] == 16000
    assert uploaded_json["avg_rms_energy"] is not None and uploaded_json["avg_rms_energy"] > 0.1

    # Explicit VAD analysis endpoint
    vad_resp = client.post(f"/api/v1/meetings/{meeting_id}/audio/analyze", headers=headers)
    assert vad_resp.status_code == 200, vad_resp.text
    vad_data = vad_resp.json()
    assert vad_data["chunks_analyzed"] == 1
    assert vad_data["quality_status"] == "good"
    assert abs(vad_data["active_speech_sec"] - 2.0) < 0.1

    # Inject deterministic ASR stub and run full pipeline
    monkeypatch.setattr(
        processing_service.asr_service, "get_asr_provider", lambda: _StubAsrProvider()
    )
    proc_resp = client.post(
        f"/api/v1/meetings/{meeting_id}/process",
        headers=headers,
        json={"run_asr": True, "generate_summary": True, "extract_tasks": True},
    )
    assert proc_resp.status_code == 200, proc_resp.text
    proc = proc_resp.json()
    assert proc["status"] == "processed"
    assert proc["asr_provider"] == "stub_whisper"
    assert proc["transcript_segments_count"] == 3
    assert proc["summary_items_created"] >= 2
    assert proc["tasks_created"] == 1

    # Verify extracted task has computed Formula (2.2) priority_score
    tasks = client.get(f"/api/v1/meetings/{meeting_id}/tasks", headers=headers).json()
    assert len(tasks) == 1
    assert tasks[0]["status"] == "pending_approval"
    assert tasks[0]["priority_score"] is not None and tasks[0]["priority_score"] > 0.0
    assert tasks[0]["timecode"] == "[00:01]"

    # Verify statistical analytics (MF-8)
    analytics_resp = client.get(f"/api/v1/meetings/{meeting_id}/analytics", headers=headers)
    assert analytics_resp.status_code == 200, analytics_resp.text
    analytics = analytics_resp.json()
    assert analytics["total_duration_sec"] == 4.0
    assert analytics["total_words"] > 15
    assert analytics["words_per_minute"] > 0.0
    assert analytics["decisions_count"] >= 1
    assert len(analytics["speaker_breakdown"]) == 2
    assert analytics["localized"]["recommended_mic_range"] == "3.0-4.0 м"

    overview = client.get("/api/v1/analytics/overview", headers=headers)
    assert overview.status_code == 200
    assert overview.json()["processed_meetings"] == 1

    # Re-running pipeline is idempotent for unassigned draft tasks
    reproc_resp = client.post(
        f"/api/v1/meetings/{meeting_id}/process",
        headers=headers,
        json={"run_asr": False, "generate_summary": True, "extract_tasks": True},
    )
    assert reproc_resp.status_code == 200, reproc_resp.text
    tasks_after = client.get(f"/api/v1/meetings/{meeting_id}/tasks", headers=headers).json()
    assert len(tasks_after) == 1

    # Markdown export uses localized Ukrainian second unit ('с')
    md_resp = client.get(
        f"/api/v1/meetings/{meeting_id}/export",
        headers={**headers, "Accept-Language": "uk"},
        params={"format": "markdown"},
    )
    assert md_resp.status_code == 200
    assert "4.0 с" in md_resp.text


def test_gemini_provider_retries_and_falls_back_on_503(monkeypatch) -> None:
    calls: list[str] = []

    def fake_post(url: str, **kwargs) -> httpx.Response:
        calls.append(url)
        request = httpx.Request("POST", url)
        if "gemini-flash-lite-latest" in url:
            return httpx.Response(
                503,
                json={"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}},
                request=request,
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '[{"section_type":"decision","content":"Ок","start_sec":0.0,"end_sec":5.0}]'
                                }
                            ]
                        }
                    }
                ]
            },
            request=request,
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(time, "sleep", lambda _sec: None)

    provider = llm_service.GeminiLLMProvider(
        api_key="test",
        model="gemini-flash-lite-latest",
    )
    items = provider.generate_summary(
        [llm_service.TranscriptInputSegment(start_sec=0.0, end_sec=5.0, text="Ок")],
        [],
        language="uk",
    )

    assert len(items) == 1
    assert items[0].section_type == "decision"
    assert items[0].content == "Ок"
    assert provider.model_name == "gemini-3.5-flash-lite"
    assert len(calls) == 3
    assert "gemini-flash-lite-latest" in calls[0]
    assert "gemini-flash-lite-latest" in calls[1]
    assert "gemini-3.5-flash-lite" in calls[2]


def test_process_meeting_handles_provider_app_error_cleanly(
    client: TestClient, monkeypatch
) -> None:
    _, token = register_and_login(client, email="err@nure.ua", locale="uk")
    headers = {"Authorization": f"Bearer {token}"}

    meeting = client.post(
        "/api/v1/meetings",
        headers=headers,
        json={"title": "Provider failure check", "language": "uk"},
    ).json()
    meeting_id = meeting["id"]

    # Seed transcript segment so processing reaches the LLM stage
    seg_resp = client.post(
        f"/api/v1/meetings/{meeting_id}/transcript",
        headers=headers,
        json={
            "segments": [
                {
                    "segment_index": 0,
                    "speaker_label": "Олег",
                    "start_sec": 0.0,
                    "end_sec": 3.0,
                    "text": "Потрібно перевірити обробку помилок провайдера.",
                }
            ]
        },
    )
    assert seg_resp.status_code == 201

    class _FailingLLMProvider:
        model_name = "failing-llm"

        def generate_summary(self, *args, **kwargs):
            raise AppError("provider_error", status_code=502)

        def extract_tasks(self, *args, **kwargs):
            return []

        def answer_rag_question(self, *args, **kwargs):
            raise AppError("provider_error", status_code=502)

    monkeypatch.setattr(
        processing_service.llm_service, "get_llm_provider", lambda: _FailingLLMProvider()
    )

    resp = client.post(
        f"/api/v1/meetings/{meeting_id}/process",
        headers=headers,
        json={"run_asr": False, "generate_summary": True, "extract_tasks": False},
    )
    assert resp.status_code == 502
    assert resp.json()["error_code"] == "provider_error"

    after = client.get(f"/api/v1/meetings/{meeting_id}", headers=headers)
    assert after.status_code == 200
    assert after.json()["status"] == "failed"
