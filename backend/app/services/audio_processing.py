from __future__ import annotations

import math
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.core.exceptions import AppError, UnprocessableError


@dataclass(frozen=True)
class SpeechInterval:
    """Detected active speech interval in seconds with average RMS energy."""

    start_sec: float
    end_sec: float
    avg_rms: float


@dataclass(frozen=True)
class AudioVadResult:
    """Result of RMS energy and adaptive Voice Activity Detection (MF-2, formula 2.1)."""

    duration_sec: float
    sample_rate_hz: int
    channels: int
    frame_ms: int
    total_frames: int
    active_frames: int
    avg_rms_energy: float
    peak_rms_energy: float
    noise_floor_rms: float
    adaptive_threshold: float
    active_speech_sec: float
    silence_sec: float
    speech_ratio: float
    snr_db: float
    quality_status: str
    speech_intervals: list[SpeechInterval]


def read_wav_mono(path: Path) -> tuple[np.ndarray, int, int, float]:
    """Read an uncompressed PCM WAV file and return normalized mono samples in [-1.0, 1.0]."""
    try:
        with wave.open(str(path), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sample_rate = wf.getframerate()
            nframes = wf.getnframes()
            comptype = wf.getcomptype()
            if comptype != "NONE" or channels < 1 or sample_rate <= 0 or nframes <= 0:
                raise UnprocessableError("invalid_wav_file")
            if sampwidth not in (1, 2, 4):
                raise UnprocessableError("invalid_wav_file")
            raw_bytes = wf.readframes(nframes)
    except AppError:
        raise
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        raise UnprocessableError("invalid_wav_file") from exc

    if sampwidth == 1:
        data = (np.frombuffer(raw_bytes, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        data = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    else:
        data = np.frombuffer(raw_bytes, dtype=np.int32).astype(np.float32) / 2147483648.0

    expected_samples = nframes * channels
    if data.size == 0 or data.size < expected_samples:
        # Handle truncated trailing frame gracefully if at least one full sample per channel exists
        usable = (data.size // channels) * channels
        if usable == 0:
            raise UnprocessableError("invalid_wav_file")
        data = data[:usable]

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    duration_sec = len(data) / float(sample_rate)
    return data, sample_rate, channels, duration_sec


def compute_frame_rms(
    samples: np.ndarray, sample_rate_hz: int, frame_ms: int = 20
) -> np.ndarray:
    """Split signal into 20-30 ms frames and compute E_RMS = sqrt((1/N) * sum(x_i^2))."""
    if samples.size == 0 or sample_rate_hz <= 0:
        return np.array([], dtype=np.float32)

    frame_len = max(1, int(round(sample_rate_hz * frame_ms / 1000.0)))
    num_full = samples.size // frame_len
    rms_values: list[float] = []

    if num_full > 0:
        framed = samples[: num_full * frame_len].reshape(num_full, frame_len)
        full_rms = np.sqrt(np.mean(np.square(framed, dtype=np.float64), axis=1))
        rms_values.extend(float(v) for v in full_rms)

    remainder = samples[num_full * frame_len :]
    if remainder.size > 0:
        tail_rms = float(np.sqrt(np.mean(np.square(remainder, dtype=np.float64))))
        rms_values.append(tail_rms)

    return np.asarray(rms_values, dtype=np.float64)


def analyze_wav_vad(
    path: Path,
    *,
    base_threshold: float = 0.02,
    frame_ms: int = 20,
) -> AudioVadResult:
    """Run RMS Energy calculation and adaptive Voice Activity Detection on a WAV recording."""
    samples, sample_rate_hz, channels, duration_sec = read_wav_mono(path)
    rms_frames = compute_frame_rms(samples, sample_rate_hz, frame_ms=frame_ms)
    if rms_frames.size == 0:
        raise UnprocessableError("invalid_wav_file")

    noise_floor_rms = float(np.percentile(rms_frames, 15))
    adaptive_threshold = max(float(base_threshold), noise_floor_rms * 1.5)
    active_mask = rms_frames >= adaptive_threshold

    total_frames = int(rms_frames.size)
    active_frames = int(np.count_nonzero(active_mask))
    frame_sec = frame_ms / 1000.0

    intervals: list[SpeechInterval] = []
    in_speech = False
    start_idx = 0

    for idx, is_active in enumerate(active_mask):
        if is_active and not in_speech:
            in_speech = True
            start_idx = idx
        elif not is_active and in_speech:
            in_speech = False
            start_s = round(start_idx * frame_sec, 3)
            end_s = round(min(duration_sec, idx * frame_sec), 3)
            mean_rms = float(np.mean(rms_frames[start_idx:idx]))
            intervals.append(
                SpeechInterval(start_sec=start_s, end_sec=end_s, avg_rms=round(mean_rms, 6))
            )

    if in_speech:
        start_s = round(start_idx * frame_sec, 3)
        end_s = round(duration_sec, 3)
        mean_rms = float(np.mean(rms_frames[start_idx:]))
        intervals.append(
            SpeechInterval(start_sec=start_s, end_sec=end_s, avg_rms=round(mean_rms, 6))
        )

    active_speech_sec = round(sum(i.end_sec - i.start_sec for i in intervals), 3)
    active_speech_sec = min(round(duration_sec, 3), active_speech_sec)
    silence_sec = round(max(0.0, duration_sec - active_speech_sec), 3)
    speech_ratio = round(active_speech_sec / duration_sec, 4) if duration_sec > 0 else 0.0

    avg_rms_energy = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    peak_rms_energy = float(np.max(rms_frames))
    speech_rms = float(np.mean(rms_frames[active_mask])) if active_frames > 0 else noise_floor_rms
    snr_db = round(
        20.0 * math.log10((speech_rms + 1e-9) / (noise_floor_rms + 1e-9)),
        2,
    )

    if active_frames == 0:
        quality_status = "silent"
    elif peak_rms_energy < base_threshold:
        quality_status = "too_quiet"
    elif snr_db < 6.0:
        quality_status = "noisy"
    else:
        quality_status = "good"

    return AudioVadResult(
        duration_sec=round(duration_sec, 3),
        sample_rate_hz=sample_rate_hz,
        channels=channels,
        frame_ms=frame_ms,
        total_frames=total_frames,
        active_frames=active_frames,
        avg_rms_energy=round(avg_rms_energy, 6),
        peak_rms_energy=round(peak_rms_energy, 6),
        noise_floor_rms=round(noise_floor_rms, 6),
        adaptive_threshold=round(adaptive_threshold, 6),
        active_speech_sec=active_speech_sec,
        silence_sec=silence_sec,
        speech_ratio=speech_ratio,
        snr_db=snr_db,
        quality_status=quality_status,
        speech_intervals=intervals,
    )


def try_extract_wav_metadata(
    path: Path,
    *,
    base_threshold: float = 0.02,
    frame_ms: int = 20,
) -> tuple[float, int, float] | None:
    """Best-effort WAV metadata extraction (duration, sample_rate, RMS); returns None if invalid."""
    try:
        vad = analyze_wav_vad(path, base_threshold=base_threshold, frame_ms=frame_ms)
        return vad.duration_sec, vad.sample_rate_hz, vad.avg_rms_energy
    except (AppError, wave.Error, EOFError, OSError, ValueError):
        return None
