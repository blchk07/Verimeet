from __future__ import annotations

import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import httpx
import numpy as np

from app.core.config import settings
from app.core.exceptions import AppError
from app.services.audio_processing import read_wav_mono


@dataclass(frozen=True)
class TranscribedSegment:
    """Single time-aligned utterance produced by an ASR backend."""

    start_sec: float
    end_sec: float
    text: str
    confidence: float | None = None
    speaker_label: str | None = None


class ASRProvider(Protocol):
    """Interface for batch speech-to-text providers (MF-3 / DE-1)."""

    provider_name: str

    def transcribe_chunks(
        self,
        chunks: list[tuple[Path, float]],
        language: str = "uk",
    ) -> list[TranscribedSegment]: ...


@lru_cache(maxsize=2)
def _load_whisper_model(model_size: str, device: str, compute_type: str) -> Any:
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AppError("provider_error", status_code=503) from exc

    return WhisperModel(model_size, device=device, compute_type=compute_type)


def _load_audio_16k_float32(path: Path) -> np.ndarray:
    """Decode PCM WAV via stdlib wave+numpy and resample to 16 kHz mono float32 for Whisper."""
    samples, sr, _channels, _duration = read_wav_mono(path)
    if sr == 16000:
        return samples.astype(np.float32, copy=False)
    target_len = max(1, int(round(samples.size * 16000.0 / float(sr))))
    x_old = np.linspace(0.0, 1.0, samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


class FasterWhisperASRProvider:
    """Local batch ASR provider powered by faster-whisper (CTranslate2)."""

    provider_name = "faster_whisper"

    def __init__(
        self,
        model_size: str = "base",
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type

    def transcribe_chunks(
        self,
        chunks: list[tuple[Path, float]],
        language: str = "uk",
    ) -> list[TranscribedSegment]:
        model = _load_whisper_model(self.model_size, self.device, self.compute_type)
        results: list[TranscribedSegment] = []
        cumulative_offset = 0.0

        for path, chunk_duration in chunks:
            audio_input = _load_audio_16k_float32(path)
            segments_iter, _info = model.transcribe(
                audio_input,
                language=language,
                vad_filter=True,
                beam_size=5,
            )
            max_local_end = 0.0
            for seg in segments_iter:
                text = (seg.text or "").strip()
                if not text:
                    continue
                start = round(cumulative_offset + max(0.0, float(seg.start)), 2)
                end = round(cumulative_offset + max(float(seg.start), float(seg.end)), 2)
                max_local_end = max(max_local_end, float(seg.end))
                avg_logprob = getattr(seg, "avg_logprob", None)
                confidence = (
                    round(min(1.0, max(0.0, math.exp(float(avg_logprob)))), 3)
                    if avg_logprob is not None
                    else None
                )
                results.append(
                    TranscribedSegment(
                        start_sec=start,
                        end_sec=end,
                        text=text,
                        confidence=confidence,
                    )
                )
            cumulative_offset += chunk_duration if chunk_duration > 0 else max_local_end

        return results


class OpenAICompatibleASRProvider:
    """HTTP client for OpenAI-compatible /audio/transcriptions endpoints."""

    provider_name = "openai_compatible"

    def __init__(self, api_key: str, base_url: str, model: str = "whisper-1") -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    def transcribe_chunks(
        self,
        chunks: list[tuple[Path, float]],
        language: str = "uk",
    ) -> list[TranscribedSegment]:
        results: list[TranscribedSegment] = []
        cumulative_offset = 0.0

        for path, chunk_duration in chunks:
            try:
                with path.open("rb") as fh:
                    resp = httpx.post(
                        f"{self.base_url}/audio/transcriptions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        data={
                            "model": self.model,
                            "language": language,
                            "response_format": "verbose_json",
                        },
                        files={"file": (path.name, fh, "audio/wav")},
                        timeout=max(60.0, settings.llm_timeout_sec),
                    )
                resp.raise_for_status()
                payload = resp.json()
            except (httpx.HTTPError, OSError, ValueError) as exc:
                raise AppError("provider_error", status_code=502) from exc

            raw_segments = payload.get("segments") or []
            max_local_end = 0.0
            if raw_segments:
                for seg in raw_segments:
                    text = str(seg.get("text", "")).strip()
                    if not text:
                        continue
                    s_local = max(0.0, float(seg.get("start", 0.0)))
                    e_local = max(s_local, float(seg.get("end", s_local)))
                    max_local_end = max(max_local_end, e_local)
                    avg_lp = seg.get("avg_logprob")
                    conf = (
                        round(min(1.0, max(0.0, math.exp(float(avg_lp)))), 3)
                        if avg_lp is not None
                        else None
                    )
                    results.append(
                        TranscribedSegment(
                            start_sec=round(cumulative_offset + s_local, 2),
                            end_sec=round(cumulative_offset + e_local, 2),
                            text=text,
                            confidence=conf,
                        )
                    )
            else:
                text = str(payload.get("text", "")).strip()
                if text:
                    end_off = chunk_duration if chunk_duration > 0 else 1.0
                    max_local_end = end_off
                    results.append(
                        TranscribedSegment(
                            start_sec=round(cumulative_offset, 2),
                            end_sec=round(cumulative_offset + end_off, 2),
                            text=text,
                        )
                    )
            cumulative_offset += chunk_duration if chunk_duration > 0 else max_local_end

        return results


def get_asr_provider() -> ASRProvider:
    """Instantiate configured ASR provider (faster-whisper or OpenAI-compatible API)."""
    mode = settings.asr_provider.strip().lower()
    if mode == "openai_compatible" and settings.asr_api_key:
        return OpenAICompatibleASRProvider(
            api_key=settings.asr_api_key,
            base_url=settings.asr_base_url,
            model=settings.asr_model,
        )
    return FasterWhisperASRProvider(
        model_size=settings.whisper_model_size,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )
