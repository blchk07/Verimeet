"""Tests for gpiozero HAL, LE-1 consent/LED interlock, BR-4 storage check, chunking, and recovery."""

import hashlib
import queue
import struct
import threading
import time
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from app.config import ConfigStore
from app.exceptions import IoTError
from app.hardware import HardwareController
from app.recorder import MeetingRecorder, repair_truncated_wav_header
from app.storage_db import LocalQueueDB


def _make_recorder(tmp_path: Path, **cfg_overrides):
    data_dir = tmp_path / "iot_data"
    store = ConfigStore(data_dir / "device_config.json", apply_env=False)
    defaults = {
        "data_dir": str(data_dir),
        "hardware_mode": "simulated",
        "audio_source": "synthetic",
        "chunk_duration_sec": 2,
        "min_free_storage_mb": 500,
    }
    defaults.update(cfg_overrides)
    store.update(defaults)
    hw = HardwareController(mode="simulated", button_pin=17, led_pin=27)
    db = LocalQueueDB(data_dir / "iot_queue.db")
    rec = MeetingRecorder(store, hw, db)
    return store, hw, db, rec


def test_le1_blocks_recording_without_consent_or_led(tmp_path: Path) -> None:
    _, hw, db, rec = _make_recorder(tmp_path)
    try:
        with pytest.raises(IoTError) as exc_info:
            rec.start_session(title="Covert attempt", consent_confirmed=False)
        assert exc_info.value.message_key == "consent_required"
        assert hw.is_led_on() is False

        # Simulate broken LED that refuses to light up
        hw.is_led_on = lambda: False  # type: ignore[method-assign]
        with pytest.raises(IoTError) as led_exc:
            rec.start_session(title="Broken LED", consent_confirmed=True)
        assert led_exc.value.message_key == "led_required"
    finally:
        hw.close()
        db.close()


def test_br4_blocks_recording_on_low_microsd(tmp_path: Path) -> None:
    _, hw, db, rec = _make_recorder(tmp_path, simulated_free_storage_mb=200)
    try:
        with pytest.raises(IoTError) as exc_info:
            rec.start_session(title="Low space", consent_confirmed=True)
        assert exc_info.value.message_key == "low_storage"
        assert exc_info.value.status_code == 507
        assert hw.led_mode == "error"
    finally:
        hw.close()
        db.close()


def test_gpio_button_chunked_recording_pause_marker_and_sha256(tmp_path: Path) -> None:
    _, hw, db, rec = _make_recorder(tmp_path, chunk_duration_sec=2)
    try:
        # Press virtual GPIO17 button via gpiozero MockFactory -> starts session with LED ON
        hw.simulate_button_press(hold_sec=0.05)
        assert rec.status_snapshot()["state"] == "recording"
        assert hw.is_led_on() is True

        time.sleep(0.5)
        rec.pause_session()
        assert rec.status_snapshot()["state"] == "paused"
        assert hw.led_mode == "paused"

        time.sleep(0.25)
        rec.resume_session()
        assert rec.status_snapshot()["state"] == "recording"
        assert hw.is_led_on() is True

        marker = rec.add_important_moment("Важлива теза")
        assert marker["timecode"].startswith("[")
        assert marker["offset_sec"] >= 0.0

        time.sleep(0.5)
        stopped = rec.stop_session()
        assert stopped["state"] == "completed"
        assert hw.is_led_on() is False

        sid = stopped["local_session_id"]
        chunks = db.list_chunks(sid)
        assert len(chunks) >= 1
        wav_path = Path(chunks[0]["file_path"])
        assert wav_path.is_file()
        expected_sha = hashlib.sha256(wav_path.read_bytes()).hexdigest()
        assert chunks[0]["sha256"] == expected_sha
        assert stopped["first_chunk_sha256"] == expected_sha
        assert len(db.list_pauses(sid)) == 1
        assert len(db.list_markers(sid)) == 1
    finally:
        hw.close()
        db.close()


def test_clock_offset_calibration(tmp_path: Path) -> None:
    _, hw, db, rec = _make_recorder(tmp_path)
    try:
        future_utc = datetime.now(timezone.utc) + timedelta(minutes=10)
        offset = rec.set_clock_offset(future_utc)
        assert 595.0 <= offset <= 605.0
        delta = (rec.now_utc() - datetime.now(timezone.utc)).total_seconds()
        assert 595.0 <= delta <= 605.0
    finally:
        hw.close()
        db.close()


def test_auto_pause_on_silence_records_pause_interval(tmp_path: Path) -> None:
    class _SilentSource:
        def __init__(self) -> None:
            self._stop = threading.Event()
            self._thread: threading.Thread | None = None

        def start(self, out_queue: queue.Queue[np.ndarray]) -> None:
            self._stop.clear()

            def _emit() -> None:
                # Feed 6 seconds of silence immediately to trigger 5s auto-pause deterministically
                for _ in range(300):
                    if self._stop.is_set():
                        break
                    out_queue.put(np.zeros(320, dtype=np.float32))

            self._thread = threading.Thread(target=_emit, daemon=True)
            self._thread.start()

        def stop(self) -> None:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=2.0)

    data_dir = tmp_path / "iot_data"
    store = ConfigStore(data_dir / "device_config.json", apply_env=False)
    store.update({"data_dir": str(data_dir), "auto_pause_silence_sec": 5.0, "chunk_duration_sec": 2})
    hw = HardwareController(mode="simulated", button_pin=17, led_pin=27)
    db = LocalQueueDB(data_dir / "iot_queue.db")
    rec = MeetingRecorder(store, hw, db, audio_source_factory=lambda _cfg: _SilentSource())
    try:
        sess = rec.start_session(title="Silence test", consent_confirmed=True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and rec.status_snapshot()["state"] != "paused":
            time.sleep(0.05)
        assert rec.status_snapshot()["state"] == "paused"
        rec.stop_session()
        assert len(db.list_pauses(sess["local_session_id"])) >= 1
    finally:
        if rec.status_snapshot()["state"] in ("recording", "paused"):
            rec.stop_session()
        hw.close()
        db.close()


def test_crash_recovery_repairs_truncated_wav_header(tmp_path: Path) -> None:
    store, hw, db, rec = _make_recorder(tmp_path)
    try:
        started = datetime.now(timezone.utc)
        sess = db.create_session(
            local_session_id="rpi-crash01",
            title="Power loss session",
            description=None,
            language="uk",
            consent_method="gpio_button",
            participants=[],
            started_at_utc=started,
        )
        chunk_dir = store.get().data_path / "chunks" / sess["local_session_id"]
        chunk_dir.mkdir(parents=True, exist_ok=True)
        wav_path = chunk_dir / "chunk_0.wav"

        # Write valid WAV header then corrupt RIFF/data sizes to 0 (simulates power cut before close)
        pcm = (np.ones(16000, dtype=np.int16) * 1000).tobytes()
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm)
        with wav_path.open("r+b") as fh:
            fh.seek(4)
            fh.write(struct.pack("<I", 0))
            fh.seek(40)
            fh.write(struct.pack("<I", 0))

        recovered = rec.recover_orphaned_chunks()
        assert recovered == 1
        assert repair_truncated_wav_header(wav_path) is False  # Already healthy now
        chunks = db.list_chunks("rpi-crash01")
        assert len(chunks) == 1
        assert chunks[0]["duration_sec"] == 1.0
        assert chunks[0]["sha256"] == hashlib.sha256(wav_path.read_bytes()).hexdigest()
    finally:
        hw.close()
        db.close()


def test_gpio_button_long_press_stops_recording(tmp_path: Path) -> None:
    data_dir = tmp_path / "iot_data"
    store = ConfigStore(data_dir / "device_config.json", apply_env=False)
    store.update(
        {
            "data_dir": str(data_dir),
            "hardware_mode": "simulated",
            "audio_source": "synthetic",
            "chunk_duration_sec": 2,
            "min_free_storage_mb": 500,
        }
    )
    hw = HardwareController(mode="simulated", button_pin=17, led_pin=27, hold_time_sec=0.25)
    db = LocalQueueDB(data_dir / "iot_queue.db")
    rec = MeetingRecorder(store, hw, db)
    try:
        # Short press starts recording
        hw.simulate_button_press(hold_sec=0.05)
        time.sleep(0.05)
        assert rec.status_snapshot()["state"] == "recording"
        assert hw.is_led_on() is True
        sid = rec.status_snapshot()["active_session"]["local_session_id"]
        assert sid is not None

        # Short press pauses recording
        time.sleep(0.25)
        hw.simulate_button_press(hold_sec=0.05)
        time.sleep(0.05)
        assert rec.status_snapshot()["state"] == "paused"

        # Short press resumes recording
        time.sleep(0.15)
        hw.simulate_button_press(hold_sec=0.05)
        time.sleep(0.05)
        assert rec.status_snapshot()["state"] == "recording"

        # Long press (hold) stops recording and turns LED off
        time.sleep(0.25)
        hw.simulate_button_hold()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and rec.status_snapshot()["state"] != "idle":
            time.sleep(0.05)

        assert rec.status_snapshot()["state"] == "idle"
        assert hw.is_led_on() is False
        saved = db.get_session(sid)
        assert saved is not None
        assert saved["state"] == "completed"
        chunks = db.list_chunks(sid)
        assert len(chunks) >= 1
        wav_path = Path(chunks[0]["file_path"])
        assert wav_path.is_file()
        assert chunks[0]["sha256"] == hashlib.sha256(wav_path.read_bytes()).hexdigest()
        assert len(db.list_pauses(sid)) == 1
    finally:
        if rec.status_snapshot()["state"] in ("recording", "paused", "low_storage"):
            rec.stop_session()
        hw.close()
        db.close()
