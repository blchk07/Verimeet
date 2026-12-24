"""Audio capture sources: USB/system microphone, WAV file streaming, and synthetic PCM."""

from __future__ import annotations

import math
import queue
import threading
import wave
from pathlib import Path
from typing import Literal, Protocol

import numpy as np

from app.dsp import resample_pcm_mono
from app.exceptions import IoTError


class AudioSource(Protocol):
    """Stream mono float32 frames in [-1.0, 1.0] into a target queue."""

    def start(self, out_queue: queue.Queue[np.ndarray]) -> None: ...

    def stop(self) -> None: ...


class SyntheticAudioSource:
    """Deterministic generator producing silence + speech-like sine bursts with low noise floor."""

    def __init__(self, sample_rate_hz: int = 16000, frame_ms: int = 20, *, realtime: bool = True) -> None:
        self.sample_rate_hz = sample_rate_hz
        self.frame_ms = frame_ms
        self.frame_len = max(1, int(round(sample_rate_hz * frame_ms / 1000.0)))
        self.realtime = realtime
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, out_queue: queue.Queue[np.ndarray]) -> None:
        self._stop_event.clear()

        def _loop() -> None:
            rng = np.random.default_rng(42)
            sample_idx = 0
            interval_sec = self.frame_ms / 1000.0
            while not self._stop_event.is_set():
                t = (sample_idx + np.arange(self.frame_len, dtype=np.float64)) / float(self.sample_rate_hz)
                cycle_pos = (sample_idx / float(self.sample_rate_hz)) % 4.0
                noise = rng.normal(0.0, 0.004, size=self.frame_len)
                if 0.6 <= cycle_pos <= 3.1:
                    carrier = 0.25 * np.sin(2.0 * math.pi * 440.0 * t) + 0.12 * np.sin(2.0 * math.pi * 880.0 * t)
                    samples = np.clip(carrier + noise, -1.0, 1.0).astype(np.float32)
                else:
                    samples = np.clip(noise, -1.0, 1.0).astype(np.float32)
                sample_idx += self.frame_len
                try:
                    out_queue.put_nowait(samples)
                except queue.Full:
                    pass
                if self.realtime:
                    self._stop_event.wait(interval_sec)

        self._thread = threading.Thread(target=_loop, daemon=True, name="iot-synth-audio")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


class WavFileAudioSource:
    """Streams frames from an existing PCM WAV file (useful for Docker/headless Lab 5 runs)."""

    def __init__(
        self,
        wav_path: Path | str,
        sample_rate_hz: int = 16000,
        frame_ms: int = 20,
        *,
        realtime: bool = True,
        loop: bool = True,
    ) -> None:
        self.wav_path = Path(wav_path)
        self.sample_rate_hz = sample_rate_hz
        self.frame_ms = frame_ms
        self.frame_len = max(1, int(round(sample_rate_hz * frame_ms / 1000.0)))
        self.realtime = realtime
        self.loop = loop
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _load_pcm_mono(self) -> np.ndarray:
        if not self.wav_path.is_file():
            raise IoTError("wav_input_missing", status_code=422)
        try:
            with wave.open(str(self.wav_path), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                src_rate = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
        except (wave.Error, OSError, EOFError) as exc:
            raise IoTError("wav_input_missing", status_code=422) from exc

        if sampwidth == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif sampwidth == 2:
            data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        elif sampwidth == 4:
            data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
        else:
            raise IoTError("wav_input_missing", status_code=422)

        if channels > 1:
            usable = (data.size // channels) * channels
            data = data[:usable].reshape(-1, channels).mean(axis=1)
        return resample_pcm_mono(data, src_rate, self.sample_rate_hz)

    def start(self, out_queue: queue.Queue[np.ndarray]) -> None:
        samples = self._load_pcm_mono()
        if samples.size == 0:
            raise IoTError("wav_input_missing", status_code=422)

        self._stop_event.clear()

        def _loop() -> None:
            pos = 0
            interval_sec = self.frame_ms / 1000.0
            while not self._stop_event.is_set():
                end = pos + self.frame_len
                if end <= samples.size:
                    frame = samples[pos:end]
                    pos = end
                else:
                    remainder = samples[pos:]
                    if self.loop:
                        pad = self.frame_len - remainder.size
                        frame = np.concatenate([remainder, samples[:pad]])
                        pos = pad % samples.size
                    else:
                        if remainder.size > 0:
                            try:
                                out_queue.put_nowait(remainder)
                            except queue.Full:
                                pass
                        break
                try:
                    out_queue.put_nowait(frame.astype(np.float32, copy=False))
                except queue.Full:
                    pass
                if self.realtime:
                    self._stop_event.wait(interval_sec)

        self._thread = threading.Thread(target=_loop, daemon=True, name="iot-wav-audio")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


class MicrophoneAudioSource:
    """Captures live audio from USB or laptop microphone with automatic rate fallback."""

    def __init__(
        self,
        sample_rate_hz: int = 16000,
        frame_ms: int = 20,
        device_index: int | None = None,
    ) -> None:
        self.sample_rate_hz = sample_rate_hz
        self.frame_ms = frame_ms
        self.device_index = device_index
        self._stream = None
        self._actual_rate = sample_rate_hz

    def start(self, out_queue: queue.Queue[np.ndarray]) -> None:
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise IoTError("audio_device_unavailable", status_code=503) from exc

        def _open_stream(rate: int):
            blocksize = max(1, int(round(rate * self.frame_ms / 1000.0)))

            def _callback(indata, frames, time_info, status) -> None:
                mono = indata[:, 0].astype(np.float32, copy=True)
                if self._actual_rate != self.sample_rate_hz:
                    mono = resample_pcm_mono(mono, self._actual_rate, self.sample_rate_hz)
                try:
                    out_queue.put_nowait(mono)
                except queue.Full:
                    pass

            stream = sd.InputStream(
                samplerate=rate,
                channels=1,
                dtype="float32",
                blocksize=blocksize,
                device=self.device_index,
                callback=_callback,
            )
            stream.start()
            return stream

        try:
            self._actual_rate = self.sample_rate_hz
            self._stream = _open_stream(self.sample_rate_hz)
        except Exception as first_exc:
            # Fallback to device native rate (e.g. 44.1 / 48 kHz cheap USB microphones)
            try:
                info = sd.query_devices(self.device_index, kind="input")
                native_rate = int(round(float(info["default_samplerate"])))
                self._actual_rate = native_rate
                self._stream = _open_stream(native_rate)
            except Exception as exc:
                raise IoTError("audio_device_unavailable", status_code=503) from (exc or first_exc)

    def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None


def build_audio_source(
    source_kind: Literal["microphone", "wav_file", "synthetic"],
    *,
    sample_rate_hz: int = 16000,
    frame_ms: int = 20,
    input_device_index: int | None = None,
    wav_input_path: str | None = None,
) -> AudioSource:
    """Factory creating the configured audio capture source."""
    if source_kind == "microphone":
        return MicrophoneAudioSource(
            sample_rate_hz=sample_rate_hz,
            frame_ms=frame_ms,
            device_index=input_device_index,
        )
    if source_kind == "wav_file":
        if not wav_input_path:
            raise IoTError("wav_input_missing", status_code=422)
        return WavFileAudioSource(wav_input_path, sample_rate_hz=sample_rate_hz, frame_ms=frame_ms)
    return SyntheticAudioSource(sample_rate_hz=sample_rate_hz, frame_ms=frame_ms)
