"""Signal processing (RMS Energy, adaptive VAD, SNR) and timeline math (Formulas 2.1 & 2.4)."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

import numpy as np


@dataclass(frozen=True)
class LiveDspMetrics:
    """Snapshot of real-time audio frame energy and VAD quality metrics."""

    rms_energy: float
    dbfs: float
    noise_floor_rms: float
    adaptive_threshold: float
    snr_db: float
    is_speech: bool
    clipping_detected: bool
    quality_status: str


@dataclass(frozen=True)
class ChunkDspMetrics:
    """Aggregated acoustic metrics persisted for each recorded WAV chunk."""

    duration_sec: float
    avg_rms_energy: float
    peak_rms_energy: float
    noise_floor_rms: float
    adaptive_threshold: float
    active_speech_sec: float
    silence_sec: float
    speech_ratio: float
    snr_db: float
    clipping_detected: bool
    quality_status: str


def compute_rms(samples: np.ndarray) -> float:
    """Compute E_RMS = sqrt((1 / N) * sum(x_i^2)) for normalized float samples in [-1, 1]."""
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))


def compute_dbfs(rms: float) -> float:
    """Convert linear RMS energy in [0, 1] to decibels relative to full scale (dBFS)."""
    return round(20.0 * math.log10(max(0.0, rms) + 1e-9), 2)


def resample_pcm_mono(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Lightweight linear resampling for USB microphones running at 44.1 or 48 kHz."""
    if samples.size == 0 or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return samples.astype(np.float32, copy=False)
    target_len = max(1, int(round(samples.size * float(dst_rate) / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def _classify_quality(
    *,
    has_active_speech: bool,
    peak_rms: float,
    base_threshold: float,
    snr_db: float,
) -> str:
    if not has_active_speech:
        return "silent"
    if peak_rms < base_threshold:
        return "too_quiet"
    if snr_db < 6.0:
        return "noisy"
    return "good"


class AdaptiveVadTracker:
    """Sliding-window adaptive Voice Activity Detection tracker (MF-2, formula 2.1)."""

    def __init__(
        self,
        *,
        base_threshold: float = 0.02,
        noise_multiplier: float = 1.5,
        history_frames: int = 250,
    ) -> None:
        self.base_threshold = float(base_threshold)
        self.noise_multiplier = float(noise_multiplier)
        self._rms_history: deque[float] = deque(maxlen=max(10, history_frames))
        self._speech_rms_history: deque[float] = deque(maxlen=max(10, history_frames))

    def process_frame(self, samples: np.ndarray) -> LiveDspMetrics:
        rms = compute_rms(samples)
        dbfs = compute_dbfs(rms)
        clipping = bool(samples.size > 0 and np.max(np.abs(samples)) >= 0.99)

        self._rms_history.append(rms)
        if len(self._rms_history) < 5:
            noise_floor = min(self._rms_history) if rms < self.base_threshold else 0.0
            adaptive_threshold = self.base_threshold
        else:
            noise_floor = float(np.percentile(np.asarray(self._rms_history, dtype=np.float64), 15))
            adaptive_threshold = max(self.base_threshold, noise_floor * self.noise_multiplier)
        is_speech = rms >= adaptive_threshold or clipping

        if is_speech:
            self._speech_rms_history.append(rms)

        speech_rms = (
            float(np.mean(self._speech_rms_history))
            if self._speech_rms_history
            else noise_floor
        )
        snr_db = round(20.0 * math.log10((speech_rms + 1e-9) / (noise_floor + 1e-9)), 2)
        peak_rms = max(self._rms_history)
        quality = _classify_quality(
            has_active_speech=bool(self._speech_rms_history),
            peak_rms=peak_rms,
            base_threshold=self.base_threshold,
            snr_db=snr_db,
        )

        return LiveDspMetrics(
            rms_energy=round(rms, 6),
            dbfs=dbfs,
            noise_floor_rms=round(noise_floor, 6),
            adaptive_threshold=round(adaptive_threshold, 6),
            snr_db=snr_db,
            is_speech=is_speech,
            clipping_detected=clipping,
            quality_status=quality,
        )


def analyze_pcm_chunk(
    samples: np.ndarray,
    sample_rate_hz: int,
    *,
    frame_ms: int = 20,
    base_threshold: float = 0.02,
    noise_multiplier: float = 1.5,
) -> ChunkDspMetrics:
    """Analyze a complete recorded WAV chunk using 20-30 ms frames and adaptive VAD."""
    if samples.size == 0 or sample_rate_hz <= 0:
        return ChunkDspMetrics(
            duration_sec=0.0,
            avg_rms_energy=0.0,
            peak_rms_energy=0.0,
            noise_floor_rms=0.0,
            adaptive_threshold=round(base_threshold, 6),
            active_speech_sec=0.0,
            silence_sec=0.0,
            speech_ratio=0.0,
            snr_db=0.0,
            clipping_detected=False,
            quality_status="silent",
        )

    duration_sec = samples.size / float(sample_rate_hz)
    frame_len = max(1, int(round(sample_rate_hz * frame_ms / 1000.0)))
    num_full = samples.size // frame_len

    frame_rms_list: list[float] = []
    if num_full > 0:
        framed = samples[: num_full * frame_len].reshape(num_full, frame_len)
        full_rms = np.sqrt(np.mean(np.square(framed, dtype=np.float64), axis=1))
        frame_rms_list.extend(float(v) for v in full_rms)
    tail = samples[num_full * frame_len :]
    if tail.size > 0:
        frame_rms_list.append(compute_rms(tail))

    rms_arr = np.asarray(frame_rms_list, dtype=np.float64)
    noise_floor = float(np.percentile(rms_arr, 15))
    adaptive_threshold = max(float(base_threshold), noise_floor * float(noise_multiplier))
    active_mask = rms_arr >= adaptive_threshold

    frame_sec = frame_ms / 1000.0
    active_frames = int(np.count_nonzero(active_mask))
    active_sec = min(duration_sec, active_frames * frame_sec)
    silence_sec = max(0.0, duration_sec - active_sec)
    speech_ratio = active_sec / duration_sec if duration_sec > 0 else 0.0

    avg_rms = compute_rms(samples)
    peak_rms = float(np.max(rms_arr))
    speech_rms = float(np.mean(rms_arr[active_mask])) if active_frames > 0 else noise_floor
    snr_db = round(20.0 * math.log10((speech_rms + 1e-9) / (noise_floor + 1e-9)), 2)
    clipping = bool(np.max(np.abs(samples)) >= 0.99)
    quality = _classify_quality(
        has_active_speech=active_frames > 0,
        peak_rms=peak_rms,
        base_threshold=base_threshold,
        snr_db=snr_db,
    )

    return ChunkDspMetrics(
        duration_sec=round(duration_sec, 3),
        avg_rms_energy=round(avg_rms, 6),
        peak_rms_energy=round(peak_rms, 6),
        noise_floor_rms=round(noise_floor, 6),
        adaptive_threshold=round(adaptive_threshold, 6),
        active_speech_sec=round(active_sec, 3),
        silence_sec=round(silence_sec, 3),
        speech_ratio=round(speech_ratio, 4),
        snr_db=snr_db,
        clipping_detected=clipping,
        quality_status=quality,
    )


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def calculate_marker_offset(
    event_time_utc: datetime,
    started_at_utc: datetime,
    pauses: Sequence[tuple[datetime, datetime]],
) -> float:
    """Compute delta_t = (t_event - t_start) - sum(overlap(pause, [t_start, t_event])) (MF-7)."""
    t_event = _ensure_utc(event_time_utc)
    t_start = _ensure_utc(started_at_utc)

    raw_elapsed = (t_event - t_start).total_seconds()
    if raw_elapsed <= 0.0:
        return 0.0

    pause_total = 0.0
    for paused_at, resumed_at in pauses:
        p_start = _ensure_utc(paused_at)
        p_end = _ensure_utc(resumed_at)
        if p_start >= t_event:
            continue
        eff_start = max(p_start, t_start)
        eff_end = min(p_end, t_event)
        if eff_end > eff_start:
            pause_total += (eff_end - eff_start).total_seconds()

    return round(max(0.0, raw_elapsed - pause_total), 2)


def estimate_remaining_minutes(
    free_mb: int,
    min_free_mb: int,
    sample_rate_hz: int,
    channels: int = 1,
    sample_width_bytes: int = 2,
) -> float:
    """Estimate remaining continuous PCM WAV recording time in minutes above reserve threshold."""
    usable_bytes = max(0, free_mb - min_free_mb) * 1024 * 1024
    bytes_per_minute = max(1, sample_rate_hz * channels * sample_width_bytes * 60)
    return round(usable_bytes / float(bytes_per_minute), 1)
