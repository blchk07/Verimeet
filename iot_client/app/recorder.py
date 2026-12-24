"""Core IoT recording engine: consent/LED interlock, chunked WAV writer, pauses, and crash recovery."""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import re
import shutil
import struct
import threading
import uuid
import wave
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from app.audio_capture import AudioSource, build_audio_source
from app.config import ConfigStore
from app.dsp import (
    AdaptiveVadTracker,
    LiveDspMetrics,
    analyze_pcm_chunk,
    calculate_marker_offset,
    estimate_remaining_minutes,
)
from app.exceptions import IoTError
from app.hardware import HardwareController
from app.i18n import (
    format_datetime_local,
    format_distance_range,
    format_storage_mb,
    format_timecode,
    to_local_datetime,
)
from app.storage_db import LocalQueueDB

_CHUNK_NAME_RE = re.compile(r"^chunk_(\d+)\.wav$")
logger = logging.getLogger(__name__)


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(65536)
            if not block:
                break
            hasher.update(block)
    return hasher.hexdigest()


def repair_truncated_wav_header(path: Path) -> bool:
    """Repair RIFF/data sizes in an unclosed 16-bit mono PCM WAV header after power loss."""
    if not path.is_file():
        return False
    size = path.stat().st_size
    if size <= 44:
        return False
    with path.open("r+b") as fh:
        header = fh.read(44)
        if len(header) < 44 or header[0:4] != b"RIFF" or header[8:12] != b"WAVE":
            return False
        riff_size = struct.unpack_from("<I", header, 4)[0]
        data_size = struct.unpack_from("<I", header, 40)[0]
        expected_riff = size - 8
        expected_data = size - 44
        if riff_size == expected_riff and data_size == expected_data:
            return False
        # Trim trailing odd byte so 16-bit PCM stays sample-aligned
        aligned_data = expected_data - (expected_data % 2)
        aligned_riff = aligned_data + 36
        fh.seek(4)
        fh.write(struct.pack("<I", aligned_riff))
        fh.seek(40)
        fh.write(struct.pack("<I", aligned_data))
        fh.truncate(44 + aligned_data)
        fh.flush()
        os.fsync(fh.fileno())
    return True


class MeetingRecorder:
    """State machine managing transparent consent-gated meeting capture on Raspberry Pi."""

    def __init__(
        self,
        config_store: ConfigStore,
        hardware: HardwareController,
        db: LocalQueueDB,
        *,
        audio_source_factory: Any | None = None,
    ) -> None:
        self.config_store = config_store
        self.hardware = hardware
        self.db = db
        self._audio_source_factory = audio_source_factory

        self._lock = threading.RLock()
        self._state: str = "idle"
        self._clock_offset_sec: float = 0.0

        self._active_session_id: str | None = None
        self._session_started_at: datetime | None = None
        self._paused_at: datetime | None = None
        self._chunk_index: int = 0
        self._last_error: str | None = None

        self._audio_source: AudioSource | None = None
        self._frame_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=512)
        self._writer_stop = threading.Event()
        self._writer_thread: threading.Thread | None = None
        self._vad_tracker = AdaptiveVadTracker()

        self._live_metrics = LiveDspMetrics(
            rms_energy=0.0,
            dbfs=-180.0,
            noise_floor_rms=0.0,
            adaptive_threshold=config_store.get().vad_base_threshold,
            snr_db=0.0,
            is_speech=False,
            clipping_detected=False,
            quality_status="silent",
        )

        self.hardware.on_button_press(self._on_gpio_button_pressed)
        self.hardware.on_button_hold(self._on_gpio_button_held)

    def now_utc(self) -> datetime:
        """Return UTC clock adjusted by smartphone clock_offset_sec (handles RPi without RTC)."""
        return datetime.now(timezone.utc) + timedelta(seconds=self._clock_offset_sec)

    def set_clock_offset(self, client_time_utc: datetime) -> float:
        """Calibrate local offset relative to companion app UTC time."""
        target = client_time_utc if client_time_utc.tzinfo else client_time_utc.replace(tzinfo=timezone.utc)
        offset = (target.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()
        with self._lock:
            self._clock_offset_sec = round(offset, 3)
            return self._clock_offset_sec

    def get_free_storage_mb(self) -> int:
        cfg = self.config_store.get()
        if cfg.simulated_free_storage_mb is not None:
            return int(cfg.simulated_free_storage_mb)
        target = cfg.data_path
        target.mkdir(parents=True, exist_ok=True)
        return int(shutil.disk_usage(target).free // (1024 * 1024))

    def _on_gpio_button_pressed(self) -> None:
        """Handle tactile GPIO button press: start (with explicit button consent) or pause/resume."""
        try:
            with self._lock:
                current = self._state
            if current in ("idle", "low_storage", "error"):
                cfg = self.config_store.get()
                local_dt = to_local_datetime(self.now_utc(), cfg.timezone)
                title = (
                    f"Зустріч {local_dt.strftime('%d.%m.%Y %H:%M')}"
                    if cfg.locale == "uk"
                    else f"Meeting {local_dt.strftime('%Y-%m-%d %H:%M')}"
                )
                self.start_session(
                    title=title,
                    participants=[],
                    consent_confirmed=True,
                    consent_method="gpio_button",
                    language=cfg.locale,
                )
            elif current == "recording":
                self.pause_session()
            elif current == "paused":
                self.resume_session()
        except IoTError as exc:
            with self._lock:
                self._last_error = exc.message_key

    def _on_gpio_button_held(self) -> None:
        """Handle long GPIO button hold (>= 2 s): safely stop session and turn LED off."""
        try:
            with self._lock:
                current = self._state
            if current in ("recording", "paused", "low_storage"):
                self.stop_session()
        except IoTError as exc:
            with self._lock:
                self._last_error = exc.message_key

    def start_session(
        self,
        *,
        title: str,
        participants: list[str] | None = None,
        consent_confirmed: bool = False,
        consent_method: str = "gpio_button",
        language: str = "uk",
        description: str | None = None,
    ) -> dict[str, Any]:
        """Start consent-gated audio capture only after verifying visible LED and MicroSD space."""
        cfg = self.config_store.get()

        with self._lock:
            if self._state in ("recording", "paused"):
                raise IoTError("session_already_active", status_code=409)

            if not consent_confirmed:
                raise IoTError("consent_required", status_code=422)

            free_mb = self.get_free_storage_mb()
            if free_mb < cfg.min_free_storage_mb:
                self._state = "low_storage"
                self._last_error = "low_storage"
                self.hardware.set_led_state("error")
                raise IoTError(
                    "low_storage",
                    status_code=507,
                    params={"free_mb": free_mb, "min_mb": cfg.min_free_storage_mb},
                )

            # LE-1: Turn on visible LED FIRST and verify actual gpiozero pin state
            self.hardware.set_led_state("recording")
            if not self.hardware.is_led_on():
                self._state = "error"
                self._last_error = "led_required"
                raise IoTError("led_required", status_code=500)

            local_session_id = f"rpi-{uuid.uuid4().hex[:12]}"
            started_at = self.now_utc()
            session = self.db.create_session(
                local_session_id=local_session_id,
                title=title.strip(),
                description=description,
                language=language if language in ("uk", "en") else cfg.locale,
                consent_method=consent_method if consent_method in ("gpio_button", "android_app") else "gpio_button",
                participants=participants or [],
                started_at_utc=started_at,
            )

            self._active_session_id = local_session_id
            self._session_started_at = started_at
            self._paused_at = None
            self._chunk_index = 0
            self._last_error = None
            self._vad_tracker = AdaptiveVadTracker(
                base_threshold=cfg.vad_base_threshold,
                noise_multiplier=cfg.vad_noise_multiplier,
            )
            self._frame_queue = queue.Queue(maxsize=512)
            self._writer_stop.clear()

            try:
                if self._audio_source_factory is not None:
                    self._audio_source = self._audio_source_factory(cfg)
                else:
                    self._audio_source = build_audio_source(
                        cfg.audio_source,
                        sample_rate_hz=cfg.sample_rate_hz,
                        frame_ms=cfg.frame_ms,
                        input_device_index=cfg.input_device_index,
                        wav_input_path=cfg.wav_input_path,
                    )
                self._audio_source.start(self._frame_queue)
            except Exception as exc:
                self.hardware.set_led_state("off")
                self._active_session_id = None
                self._session_started_at = None
                self._state = "error"
                self._last_error = exc.message_key if isinstance(exc, IoTError) else "audio_device_unavailable"
                self.db.update_session(local_session_id, state="completed", ended_at_utc=self.now_utc().isoformat())
                if isinstance(exc, IoTError):
                    raise
                raise IoTError("audio_device_unavailable", status_code=503) from exc

            self._state = "recording"
            self._writer_thread = threading.Thread(
                target=self._writer_loop,
                args=(local_session_id, cfg.data_path / "chunks" / local_session_id),
                daemon=True,
                name=f"iot-writer-{local_session_id}",
            )
            self._writer_thread.start()
            return session

    def _flush_chunk(
        self,
        *,
        session_id: str,
        session_dir: Path,
        chunk_index: int,
        frames: list[np.ndarray],
        sample_rate_hz: int,
        frame_ms: int,
        base_threshold: float,
        noise_multiplier: float,
    ) -> dict[str, Any] | None:
        if not frames:
            return None
        samples = np.concatenate(frames).astype(np.float32, copy=False)
        if samples.size == 0:
            return None

        metrics = analyze_pcm_chunk(
            samples,
            sample_rate_hz,
            frame_ms=frame_ms,
            base_threshold=base_threshold,
            noise_multiplier=noise_multiplier,
        )

        session_dir.mkdir(parents=True, exist_ok=True)
        wav_path = session_dir / f"chunk_{chunk_index}.wav"
        pcm16 = np.clip(samples * 32767.0, -32768.0, 32767.0).astype(np.int16)

        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate_hz)
            wf.writeframes(pcm16.tobytes())
        with wav_path.open("r+b") as fh:
            fh.flush()
            os.fsync(fh.fileno())

        sha256 = _sha256_file(wav_path)
        size_bytes = wav_path.stat().st_size
        self.db.add_chunk(
            local_session_id=session_id,
            chunk_index=chunk_index,
            file_path=str(wav_path),
            file_size_bytes=size_bytes,
            sha256=sha256,
            duration_sec=metrics.duration_sec,
            sample_rate_hz=sample_rate_hz,
            avg_rms_energy=metrics.avg_rms_energy,
            snr_db=metrics.snr_db,
            speech_ratio=metrics.speech_ratio,
            quality_status=metrics.quality_status,
        )
        return {
            "chunk_index": chunk_index,
            "sha256": sha256,
            "metrics": metrics,
        }

    def _writer_loop(self, session_id: str, session_dir: Path) -> None:
        cfg = self.config_store.get()
        chunk_target_samples = cfg.sample_rate_hz * cfg.chunk_duration_sec
        frames_buffer: list[np.ndarray] = []
        buffered_samples = 0
        consecutive_silence_sec = 0.0
        auto_paused = False

        try:
            while not self._writer_stop.is_set() or not self._frame_queue.empty():
                try:
                    frame = self._frame_queue.get(timeout=0.1)
                except queue.Empty:
                    continue

                live = self._vad_tracker.process_frame(frame)
                with self._lock:
                    self._live_metrics = live
                    state = self._state

                if state == "paused" and not auto_paused:
                    continue

                # MF-2: Optional silence auto-pause saves traffic & MicroSD without distorting timeline
                if cfg.auto_pause_silence_sec >= 5.0:
                    frame_sec = frame.size / float(cfg.sample_rate_hz)
                    if live.is_speech:
                        consecutive_silence_sec = 0.0
                        if auto_paused:
                            self.resume_session()
                            auto_paused = False
                    else:
                        consecutive_silence_sec += frame_sec
                        if not auto_paused and consecutive_silence_sec >= cfg.auto_pause_silence_sec:
                            self.pause_session()
                            auto_paused = True
                            continue
                        if auto_paused:
                            continue

                frames_buffer.append(frame)
                buffered_samples += frame.size

                if buffered_samples >= chunk_target_samples:
                    idx = self._chunk_index
                    self._flush_chunk(
                        session_id=session_id,
                        session_dir=session_dir,
                        chunk_index=idx,
                        frames=frames_buffer,
                        sample_rate_hz=cfg.sample_rate_hz,
                        frame_ms=cfg.frame_ms,
                        base_threshold=cfg.vad_base_threshold,
                        noise_multiplier=cfg.vad_noise_multiplier,
                    )
                    self._chunk_index += 1
                    frames_buffer.clear()
                    buffered_samples = 0

                    # BR-4 runtime protection if MicroSD drops below reserve during recording
                    if self.get_free_storage_mb() < cfg.min_free_storage_mb:
                        with self._lock:
                            self._state = "low_storage"
                            self._last_error = "low_storage"
                        self.hardware.set_led_state("error")
                        break

            # Flush trailing audio chunk (drop empty silent tail when auto-pause is active)
            if frames_buffer:
                should_drop_silent_tail = (
                    cfg.auto_pause_silence_sec >= 5.0
                    and self._chunk_index > 0
                    and all(
                        not self._vad_tracker.process_frame(f).is_speech
                        for f in frames_buffer[-5:]
                    )
                    and auto_paused
                )
                if not should_drop_silent_tail:
                    self._flush_chunk(
                        session_id=session_id,
                        session_dir=session_dir,
                        chunk_index=self._chunk_index,
                        frames=frames_buffer,
                        sample_rate_hz=cfg.sample_rate_hz,
                        frame_ms=cfg.frame_ms,
                        base_threshold=cfg.vad_base_threshold,
                        noise_multiplier=cfg.vad_noise_multiplier,
                    )
                    self._chunk_index += 1
        except Exception:
            logger.exception("Audio writer loop failed for session %s", session_id)
            with self._lock:
                self._last_error = "audio_device_unavailable"

    def pause_session(self) -> dict[str, Any]:
        """Pause active recording and start tracking pause interval for Formula (2.4)."""
        with self._lock:
            if self._state == "paused":
                raise IoTError("session_already_paused", status_code=409)
            if self._state != "recording" or not self._active_session_id:
                raise IoTError("no_active_session", status_code=409)
            self._paused_at = self.now_utc()
            self._state = "paused"
            self.hardware.set_led_state("paused")
            self.db.update_session(self._active_session_id, state="paused")
            return {"state": self._state, "paused_at_utc": self._paused_at.isoformat()}

    def resume_session(self) -> dict[str, Any]:
        """Resume a paused recording and persist the closed [paused_at, resumed_at] interval."""
        with self._lock:
            if self._state != "paused" or not self._active_session_id:
                raise IoTError("session_not_paused", status_code=409)
            resumed_at = self.now_utc()
            if self._paused_at is not None and resumed_at > self._paused_at:
                self.db.add_pause(self._active_session_id, self._paused_at, resumed_at)
            self._paused_at = None
            self._state = "recording"
            self.hardware.set_led_state("recording")
            self.db.update_session(self._active_session_id, state="recording")
            return {"state": self._state, "resumed_at_utc": resumed_at.isoformat()}

    def add_important_moment(
        self, label: str | None = None, *, event_time_utc: datetime | None = None
    ) -> dict[str, Any]:
        """Bookmark an important moment with pause-adjusted offset_sec (Formula 2.4)."""
        with self._lock:
            if not self._active_session_id or self._session_started_at is None:
                raise IoTError("no_active_session", status_code=409)
            sid = self._active_session_id
            started_at = self._session_started_at
            active_pause_start = self._paused_at

        ev_time = event_time_utc or self.now_utc()
        if ev_time.tzinfo is None:
            ev_time = ev_time.replace(tzinfo=timezone.utc)

        pauses = [
            (datetime.fromisoformat(p["paused_at_utc"]), datetime.fromisoformat(p["resumed_at_utc"]))
            for p in self.db.list_pauses(sid)
        ]
        if active_pause_start is not None and ev_time > active_pause_start:
            pauses.append((active_pause_start, ev_time))

        offset_sec = calculate_marker_offset(ev_time, started_at, pauses)
        marker = self.db.add_marker(
            sid,
            event_time_utc=ev_time,
            offset_sec=offset_sec,
            label=label.strip() if label else None,
        )
        marker["timecode"] = format_timecode(offset_sec)
        return marker

    def stop_session(self) -> dict[str, Any]:
        """Stop audio capture, finalize WAV chunk + SHA-256, turn LED off, and queue for sync."""
        with self._lock:
            if self._state not in ("recording", "paused", "low_storage") or not self._active_session_id:
                raise IoTError("no_active_session", status_code=409)
            sid = self._active_session_id
            source = self._audio_source
            writer = self._writer_thread
            paused_at = self._paused_at
            ended_at = self.now_utc()

        if source is not None:
            source.stop()
        self._writer_stop.set()
        if writer is not None:
            writer.join(timeout=5.0)

        if paused_at is not None and ended_at > paused_at:
            self.db.add_pause(sid, paused_at, ended_at)

        self.db.update_session(sid, state="completed", ended_at_utc=ended_at.isoformat())
        self.hardware.set_led_state("off")

        with self._lock:
            self._audio_source = None
            self._writer_thread = None
            self._active_session_id = None
            self._session_started_at = None
            self._paused_at = None
            self._state = "idle"

        return self.db.get_session(sid) or {"local_session_id": sid, "state": "completed"}

    def recover_orphaned_chunks(self) -> int:
        """Scan local chunk folders on startup and repair any unclosed WAV files after crash."""
        chunks_root = self.config_store.get().data_path / "chunks"
        if not chunks_root.is_dir():
            return 0
        recovered = 0
        cfg = self.config_store.get()
        for session_dir in chunks_root.iterdir():
            if not session_dir.is_dir():
                continue
            sid = session_dir.name
            if self.db.get_session(sid) is None:
                continue
            for wav_path in sorted(session_dir.glob("chunk_*.wav")):
                match = _CHUNK_NAME_RE.match(wav_path.name)
                if not match:
                    continue
                idx = int(match.group(1))
                repaired = repair_truncated_wav_header(wav_path)
                if self.db.get_chunk(sid, idx) is not None and not repaired:
                    continue
                try:
                    with wave.open(str(wav_path), "rb") as wf:
                        sr = wf.getframerate()
                        raw = wf.readframes(wf.getnframes())
                    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                    metrics = analyze_pcm_chunk(
                        samples,
                        sr,
                        frame_ms=cfg.frame_ms,
                        base_threshold=cfg.vad_base_threshold,
                        noise_multiplier=cfg.vad_noise_multiplier,
                    )
                    self.db.add_chunk(
                        local_session_id=sid,
                        chunk_index=idx,
                        file_path=str(wav_path),
                        file_size_bytes=wav_path.stat().st_size,
                        sha256=_sha256_file(wav_path),
                        duration_sec=metrics.duration_sec,
                        sample_rate_hz=sr,
                        avg_rms_energy=metrics.avg_rms_energy,
                        snr_db=metrics.snr_db,
                        speech_ratio=metrics.speech_ratio,
                        quality_status=metrics.quality_status,
                    )
                    recovered += 1
                except (wave.Error, OSError, ValueError):
                    continue
        return recovered

    def status_snapshot(self, *, locale_override: str | None = None) -> dict[str, Any]:
        """Build complete localized device status payload for smartphone API and simulator."""
        cfg = self.config_store.get()
        eff_locale = locale_override or cfg.locale
        free_mb = self.get_free_storage_mb()
        remaining_min = estimate_remaining_minutes(
            free_mb, cfg.min_free_storage_mb, cfg.sample_rate_hz, cfg.channels
        )

        with self._lock:
            state = self._state
            sid = self._active_session_id
            started_at = self._session_started_at
            paused_at = self._paused_at
            live = asdict(self._live_metrics)
            last_error = self._last_error
            clock_offset = self._clock_offset_sec

        active_session: dict[str, Any] | None = None
        if sid is not None:
            session_row = self.db.get_session(sid)
            pauses = self.db.list_pauses(sid)
            total_pause_sec = sum(
                max(
                    0.0,
                    (datetime.fromisoformat(p["resumed_at_utc"]) - datetime.fromisoformat(p["paused_at_utc"])).total_seconds(),
                )
                for p in pauses
            )
            if paused_at is not None:
                total_pause_sec += max(0.0, (self.now_utc() - paused_at).total_seconds())
            active_session = {
                "local_session_id": sid,
                "meeting_id": session_row.get("remote_meeting_id") if session_row else None,
                "title": session_row.get("title") if session_row else None,
                "started_at_utc": started_at.isoformat() if started_at else None,
                "started_at_local": format_datetime_local(started_at, cfg.timezone, eff_locale),
                "total_pause_sec": round(total_pause_sec, 2),
                "chunks_recorded": self._chunk_index,
                "markers_count": len(self.db.list_markers(sid)),
            }

        return {
            "device_name": cfg.device_name,
            "hardware_id": cfg.hardware_id,
            "firmware_version": cfg.firmware_version,
            "hardware_mode": self.hardware.mode,
            "audio_source": cfg.audio_source,
            "state": state,
            "led_on": self.hardware.is_led_on(),
            "led_mode": self.hardware.led_mode,
            "offline_mode": cfg.offline_mode,
            "storage_free_mb": free_mb,
            "storage_free_formatted": format_storage_mb(free_mb, cfg.unit_system, eff_locale),
            "min_free_storage_mb": cfg.min_free_storage_mb,
            "low_storage_warning": free_mb < cfg.min_free_storage_mb,
            "estimated_remaining_min": remaining_min,
            "recommended_mic_range": format_distance_range(3.0, 4.0, cfg.unit_system, eff_locale),
            "clock_offset_sec": clock_offset,
            "dsp": live,
            "active_session": active_session,
            "queue": self.db.queue_summary(),
            "last_error": last_error,
            "localization": {
                "locale": eff_locale,
                "timezone": cfg.timezone,
                "unit_system": cfg.unit_system,
                "charset": "UTF-8",
                "text_direction": "ltr",
                "device_time_local": format_datetime_local(self.now_utc(), cfg.timezone, eff_locale),
            },
        }
