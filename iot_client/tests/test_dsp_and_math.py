"""Unit tests for Formula (2.1) RMS/VAD, Formula (2.4) pauses, resampling, and MicroSD math."""

import math
from datetime import datetime, timedelta, timezone

import numpy as np

from app.dsp import (
    AdaptiveVadTracker,
    analyze_pcm_chunk,
    calculate_marker_offset,
    compute_dbfs,
    compute_rms,
    estimate_remaining_minutes,
    resample_pcm_mono,
)


def test_formula_2_1_rms_and_dbfs() -> None:
    const_sig = np.full(320, 0.25, dtype=np.float32)
    assert abs(compute_rms(const_sig) - 0.25) < 1e-6

    t = np.linspace(0.0, 1.0, 16000, endpoint=False)
    sine = (0.5 * np.sin(2.0 * math.pi * 440.0 * t)).astype(np.float32)
    expected_rms = 0.5 / math.sqrt(2.0)
    assert abs(compute_rms(sine) - expected_rms) < 1e-4
    assert abs(compute_dbfs(expected_rms) - (-9.03)) < 0.1
    assert compute_dbfs(0.0) <= -179.0


def test_adaptive_vad_and_quality_classification() -> None:
    sr = 16000
    t = np.linspace(0.0, 2.0, 2 * sr, endpoint=False)
    silence = np.zeros(sr, dtype=np.float32)
    speech = (0.35 * np.sin(2.0 * math.pi * 440.0 * t)).astype(np.float32)
    combined = np.concatenate([silence, speech, silence])

    metrics = analyze_pcm_chunk(combined, sr, frame_ms=20, base_threshold=0.02, noise_multiplier=1.5)
    assert metrics.duration_sec == 4.0
    assert abs(metrics.active_speech_sec - 2.0) < 0.05
    assert abs(metrics.silence_sec - 2.0) < 0.05
    assert abs(metrics.speech_ratio - 0.5) < 0.02
    assert metrics.quality_status == "good"
    assert metrics.clipping_detected is False

    # Pure silence
    silent_metrics = analyze_pcm_chunk(np.zeros(sr, dtype=np.float32), sr)
    assert silent_metrics.quality_status == "silent"
    assert silent_metrics.active_speech_sec == 0.0

    # Clipping detection
    clipped = np.full(320, 1.0, dtype=np.float32)
    tracker = AdaptiveVadTracker(base_threshold=0.02)
    live = tracker.process_frame(clipped)
    assert live.clipping_detected is True
    assert live.is_speech is True


def test_resample_48k_to_16k() -> None:
    src = np.sin(np.linspace(0.0, 2.0 * math.pi * 10, 48000, endpoint=False)).astype(np.float32)
    dst = resample_pcm_mono(src, 48000, 16000)
    assert dst.size == 16000
    assert dst.dtype == np.float32


def test_formula_2_4_pause_adjusted_marker_offset() -> None:
    start = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)
    pauses = [
        (start + timedelta(seconds=10), start + timedelta(seconds=15)),  # 5s pause
        (start + timedelta(seconds=30), start + timedelta(seconds=40)),  # 10s pause (after event)
    ]
    event = start + timedelta(seconds=23)
    # 23s raw elapsed - 5s earlier pause = 18s (later pause ignored)
    assert calculate_marker_offset(event, start, pauses) == 18.0

    # Event occurring during a pause clamps pause overlap at event time
    during_pause = start + timedelta(seconds=13)
    assert calculate_marker_offset(during_pause, start, pauses) == 10.0

    # Event before session start clamps at 0.0
    before = start - timedelta(seconds=5)
    assert calculate_marker_offset(before, start, pauses) == 0.0


def test_estimate_remaining_minutes_microsd() -> None:
    # 16 kHz * 1 ch * 2 B * 60s = 1,920,000 bytes/min (~1.831 MiB/min)
    mins = estimate_remaining_minutes(free_mb=1500, min_free_mb=500, sample_rate_hz=16000)
    assert abs(mins - 546.1) < 0.5
    assert estimate_remaining_minutes(free_mb=400, min_free_mb=500, sample_rate_hz=16000) == 0.0
