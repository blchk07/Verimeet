import io
import math
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from app.core.i18n import (
    format_datetime_local,
    format_distance_range,
    format_storage_bytes,
    locale_sort_key,
)
from app.services.audio_processing import analyze_wav_vad, compute_frame_rms
from app.services.embedding_service import LocalHashedTfidfEmbedder, cosine_similarity
from app.services.priority_service import calculate_task_priority
from app.services.timeline_service import calculate_timeline_offset


def _write_test_wav(path: Path, sample_rate: int = 16000) -> None:
    """Create 4s 16-bit PCM WAV: 1s silence + 2s 440Hz sine (amp 0.5) + 1s silence."""
    silence = np.zeros(sample_rate, dtype=np.int16)
    t = np.linspace(0.0, 2.0, 2 * sample_rate, endpoint=False)
    tone = (0.5 * 32767.0 * np.sin(2.0 * math.pi * 440.0 * t)).astype(np.int16)
    samples = np.concatenate([silence, tone, silence])

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    path.write_bytes(buf.getvalue())


def test_formula_2_1_wav_rms_and_adaptive_vad(tmp_path: Path) -> None:
    wav_path = tmp_path / "sample.wav"
    _write_test_wav(wav_path)

    vad = analyze_wav_vad(wav_path, base_threshold=0.02, frame_ms=20)
    assert vad.duration_sec == 4.0
    assert vad.sample_rate_hz == 16000
    assert vad.quality_status == "good"
    # Theoretical RMS of sine wave with amplitude 0.5 is 0.5 / sqrt(2) ~= 0.3536
    assert abs(vad.peak_rms_energy - (0.5 / math.sqrt(2.0))) < 0.01
    assert abs(vad.active_speech_sec - 2.0) < 0.05
    assert abs(vad.silence_sec - 2.0) < 0.05
    assert abs(vad.speech_ratio - 0.5) < 0.02
    assert len(vad.speech_intervals) == 1
    assert abs(vad.speech_intervals[0].start_sec - 1.0) < 0.05
    assert abs(vad.speech_intervals[0].end_sec - 3.0) < 0.05

    # Direct frame RMS verification on constant signal x = 0.25 -> E_RMS = 0.25
    const_sig = np.full(320, 0.25, dtype=np.float32)
    rms = compute_frame_rms(const_sig, 16000, frame_ms=20)
    assert rms.size == 1
    assert abs(float(rms[0]) - 0.25) < 1e-6


def test_formula_2_2_task_priority_scoring() -> None:
    now = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)

    # d = 0 (due now -> U = 1.0), C = 0.9, B = 1 -> S = 0.4*0.9 + 0.4*1.0 + 0.2*1.0 = 0.96
    high = calculate_task_priority(
        semantic_importance=0.9,
        due_date=now,
        has_important_marker=True,
        weights=(0.4, 0.4, 0.2),
        now=now,
    )
    assert high.urgency_u == 1.0
    assert high.priority_score == 0.96

    # d = 3 days -> U = 1/(1+3) = 0.25; C = 0.5; B = 0 -> S = 0.4*0.5 + 0.4*0.25 = 0.30
    medium = calculate_task_priority(
        semantic_importance=0.5,
        due_date=now + timedelta(days=3),
        has_important_marker=False,
        weights=(0.4, 0.4, 0.2),
        now=now,
    )
    assert medium.urgency_u == 0.25
    assert medium.priority_score == 0.3

    # No deadline -> U = 0.0
    no_due = calculate_task_priority(
        semantic_importance=0.8,
        due_date=None,
        has_important_marker=False,
        weights=(0.4, 0.4, 0.2),
        now=now,
    )
    assert no_due.urgency_u == 0.0
    assert no_due.priority_score == 0.32


def test_formula_2_3_cosine_similarity_and_local_embedder() -> None:
    assert cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0, 0.0]) == 1.0
    assert cosine_similarity([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == -1.0
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0

    embedder = LocalHashedTfidfEmbedder()
    vecs = embedder.embed_texts(
        [
            "Налаштувати TLS-сертифікати для Raspberry Pi Zero 2 W",
            "Купити каву та печиво в офіс на п'ятницю",
            "Де оновити сертифікат безпеки пристрою Raspberry Pi?",
        ]
    )
    assert len(vecs) == 3
    assert len(vecs[0]) == 384
    sim_relevant = cosine_similarity(vecs[2], vecs[0])
    sim_unrelated = cosine_similarity(vecs[2], vecs[1])
    assert sim_relevant > sim_unrelated


def test_formula_2_4_pause_adjusted_timeline_offset() -> None:
    t_start = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    pauses = [
        (t_start + timedelta(seconds=60), t_start + timedelta(seconds=90)),  # 30s pause
        (t_start + timedelta(seconds=150), t_start + timedelta(seconds=170)),  # 20s pause
    ]

    # Event before first pause (t = 45s -> 45s)
    assert calculate_timeline_offset(t_start + timedelta(seconds=45), t_start, pauses) == 45.0
    # Event inside first pause (t = 75s -> clamps at pause start 60s)
    assert calculate_timeline_offset(t_start + timedelta(seconds=75), t_start, pauses) == 60.0
    # Event between pauses (t = 120s -> 120 - 30 = 90s)
    assert calculate_timeline_offset(t_start + timedelta(seconds=120), t_start, pauses) == 90.0
    # Event after both pauses (t = 200s -> 200 - 30 - 20 = 150s)
    assert calculate_timeline_offset(t_start + timedelta(seconds=200), t_start, pauses) == 150.0


def test_i18n_ukrainian_collation_timezones_and_units() -> None:
    names = ["Їжак", "Галина", "Ґанок", "Євген", "Дмитро", "Іван", "Емма", "Ирій"]
    sorted_uk = sorted(names, key=lambda s: locale_sort_key(s, "uk"))
    assert sorted_uk == ["Галина", "Ґанок", "Дмитро", "Емма", "Євген", "Ирій", "Іван", "Їжак"]

    utc_dt = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    kyiv_str = format_datetime_local(utc_dt, "Europe/Kyiv", "uk")
    ny_str = format_datetime_local(utc_dt, "America/New_York", "en")
    assert kyiv_str == "01.12.2026 14:00:00 (UTC+02:00)"
    assert ny_str == "2026-12-01 07:00:00 AM (UTC-05:00)"

    assert format_distance_range(3.0, 4.0, "metric", "uk") == "3.0-4.0 м"
    assert format_distance_range(3.0, 4.0, "imperial", "en") == "9.8-13.1 ft"
    assert format_storage_bytes(2_500_000, "metric", "uk") == "2.50 МБ"
    assert format_storage_bytes(2 * 1024 * 1024, "imperial", "en") == "2.00 MiB"
