"""HTTPS/mTLS sync client and background worker for offline-to-online server synchronization."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import ConfigStore
from app.exceptions import IoTError
from app.recorder import MeetingRecorder
from app.storage_db import LocalQueueDB

logger = logging.getLogger(__name__)


def _build_tls_options(
    *, verify_tls: bool, ca_cert_path: str | None, client_cert_path: str | None, client_key_path: str | None
) -> tuple[bool | str, tuple[str, str] | None]:
    verify: bool | str = ca_cert_path if ca_cert_path else verify_tls
    cert = (
        (client_cert_path, client_key_path)
        if client_cert_path and client_key_path
        else None
    )
    return verify, cert


class BackendSyncClient:
    """Uploads heartbeats, sessions, SHA-256 WAV chunks, pauses, and markers to VeriMeet API."""

    def __init__(
        self,
        config_store: ConfigStore,
        db: LocalQueueDB,
        recorder: MeetingRecorder,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config_store = config_store
        self.db = db
        self.recorder = recorder
        self._external_client = http_client

        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self.sync_status: str = "idle"
        self.last_sync_at_utc: str | None = None
        self.last_error: str | None = None
        self._consecutive_failures: int = 0

    def _client(self) -> tuple[httpx.Client, bool]:
        if self._external_client is not None:
            return self._external_client, False
        cfg = self.config_store.get()
        verify, cert = _build_tls_options(
            verify_tls=cfg.verify_tls,
            ca_cert_path=cfg.ca_cert_path,
            client_cert_path=cfg.client_cert_path,
            client_key_path=cfg.client_key_path,
        )
        client = httpx.Client(
            base_url=cfg.server_url,
            verify=verify,
            cert=cert,
            timeout=30.0,
        )
        return client, True

    def _headers(self) -> dict[str, str]:
        return {"X-Device-Token": self.config_store.get().device_token}

    def send_heartbeat(self) -> bool:
        """Send device MicroSD telemetry and recording LED state to backend."""
        cfg = self.config_store.get()
        if cfg.offline_mode or not cfg.device_token:
            return False
        client, should_close = self._client()
        try:
            resp = client.post(
                "/api/v1/device/heartbeat",
                headers=self._headers(),
                json={
                    "storage_free_mb": self.recorder.get_free_storage_mb(),
                    "is_recording": self.hardware_is_recording(),
                    "firmware_version": cfg.firmware_version,
                },
            )
            if resp.status_code in (401, 403):
                self._set_status("auth_error", f"HTTP {resp.status_code}")
                return False
            resp.raise_for_status()
            return True
        except httpx.HTTPError as exc:
            self._set_status("offline_backoff", str(exc))
            return False
        finally:
            if should_close:
                client.close()

    def hardware_is_recording(self) -> bool:
        return self.recorder.hardware.is_led_on()

    def _set_status(self, status: str, error: str | None = None) -> None:
        with self._lock:
            self.sync_status = status
            self.last_error = error
            if status == "ok":
                self.last_sync_at_utc = self.recorder.now_utc().isoformat()
                self._consecutive_failures = 0
            elif status == "offline_backoff":
                self._consecutive_failures += 1

    def next_backoff_sec(self) -> float:
        cfg = self.config_store.get()
        with self._lock:
            failures = self._consecutive_failures
        if failures <= 0:
            return float(cfg.sync_interval_sec)
        delay = float(cfg.sync_interval_sec) * (2 ** min(failures, 6))
        return min(delay, float(cfg.max_backoff_sec))

    def sync_once(self) -> dict[str, Any]:
        """Synchronize all pending sessions in deterministic order (serialized across threads)."""
        with self._sync_lock:
            return self._sync_once_locked()

    def _sync_once_locked(self) -> dict[str, Any]:
        cfg = self.config_store.get()
        result: dict[str, Any] = {
            "status": "skipped",
            "sessions_synced": 0,
            "chunks_uploaded": 0,
            "markers_uploaded": 0,
        }
        if cfg.offline_mode:
            self._set_status("offline")
            result["status"] = "offline"
            return result
        if not cfg.device_token:
            self._set_status("unprovisioned")
            result["status"] = "unprovisioned"
            return result

        pending = self.db.list_pending_sessions()
        if not pending:
            self._set_status("ok")
            result["status"] = "ok"
            return result

        client, should_close = self._client()
        try:
            for session in pending:
                sid = session["local_session_id"]
                meeting_id = session.get("remote_meeting_id")
                chunks = self.db.list_chunks(sid)

                # 1. Idempotent session registration with explicit consent and first_chunk_sha256
                if not session["session_registered"] or not meeting_id:
                    first_sha = session.get("first_chunk_sha256")
                    if not first_sha and chunks and chunks[0]["chunk_index"] == 0:
                        first_sha = chunks[0]["sha256"]
                    payload: dict[str, Any] = {
                        "local_session_id": sid,
                        "title": session["title"],
                        "description": session.get("description"),
                        "language": session["language"],
                        "started_at": session["started_at_utc"],
                        "led_on": True,
                        "consent_method": session["consent_method"],
                        "participants": session["participants"],
                    }
                    if first_sha:
                        payload["first_chunk_sha256"] = first_sha

                    resp = client.post(
                        "/api/v1/device/sessions",
                        headers=self._headers(),
                        json=payload,
                    )
                    if resp.status_code in (401, 403):
                        self._set_status("auth_error", f"HTTP {resp.status_code}")
                        result["status"] = "auth_error"
                        return result
                    resp.raise_for_status()
                    meeting_id = resp.json()["meeting_id"]
                    self.db.update_session(
                        sid,
                        remote_meeting_id=meeting_id,
                        session_registered=True,
                        last_error=None,
                    )

                # 2. Upload unsynced WAV chunks in ascending chunk_index order with SHA-256
                unsynced_chunks = self.db.list_chunks(sid, unsynced_only=True)
                chunk_error = False
                for chunk in unsynced_chunks:
                    path = Path(chunk["file_path"])
                    if not path.is_file():
                        self.db.mark_chunk_synced(chunk["id"], error="missing_file")
                        chunk_error = True
                        continue
                    with path.open("rb") as fh:
                        resp = client.post(
                            f"/api/v1/meetings/{meeting_id}/audio",
                            headers={
                                **self._headers(),
                                "X-Checksum-SHA256": chunk["sha256"],
                            },
                            data={
                                "chunk_index": str(chunk["chunk_index"]),
                                "duration_sec": str(max(0.01, float(chunk["duration_sec"]))),
                                "sample_rate_hz": str(int(chunk["sample_rate_hz"])),
                                "avg_rms_energy": str(float(chunk["avg_rms_energy"])),
                            },
                            files={"file": (path.name, fh, "audio/wav")},
                        )
                    if resp.status_code in (200, 201, 409):
                        self.db.mark_chunk_synced(chunk["id"])
                        result["chunks_uploaded"] += 1
                    elif resp.status_code in (401, 403):
                        self._set_status("auth_error", f"HTTP {resp.status_code}")
                        result["status"] = "auth_error"
                        return result
                    elif resp.status_code == 400:
                        self.db.mark_chunk_synced(chunk["id"], error="checksum_mismatch")
                        chunk_error = True
                    else:
                        resp.raise_for_status()

                # 3. Finish session and transmit pauses so server applies Formula (2.4)
                is_completed = session["state"] == "completed" and session.get("ended_at_utc")
                if is_completed and not session["finish_synced"]:
                    pauses = [
                        {"paused_at": p["paused_at_utc"], "resumed_at": p["resumed_at_utc"]}
                        for p in self.db.list_pauses(sid)
                    ]
                    resp = client.post(
                        f"/api/v1/device/sessions/{meeting_id}/finish",
                        headers=self._headers(),
                        json={"ended_at": session["ended_at_utc"], "pauses": pauses},
                    )
                    if resp.status_code in (401, 403):
                        self._set_status("auth_error", f"HTTP {resp.status_code}")
                        result["status"] = "auth_error"
                        return result
                    resp.raise_for_status()
                    self.db.update_session(sid, finish_synced=True, last_error=None)
                    session["finish_synced"] = True

                # 4. Sync important_moment markers (server computes delta_t using saved pauses)
                unsynced_markers = self.db.list_markers(sid, unsynced_only=True)
                for marker in unsynced_markers:
                    resp = client.post(
                        f"/api/v1/meetings/{meeting_id}/markers",
                        headers=self._headers(),
                        json={
                            "event_time_utc": marker["event_time_utc"],
                            "label": marker["label"],
                        },
                    )
                    if resp.status_code in (200, 201):
                        self.db.mark_marker_synced(marker["id"])
                        result["markers_uploaded"] += 1
                    elif resp.status_code in (401, 403):
                        self._set_status("auth_error", f"HTTP {resp.status_code}")
                        result["status"] = "auth_error"
                        return result
                    else:
                        resp.raise_for_status()

                # 5. Mark session completely synced once finished with zero pending artifacts
                if (
                    is_completed
                    and session["finish_synced"]
                    and not chunk_error
                    and not self.db.list_chunks(sid, unsynced_only=True)
                    and not self.db.list_markers(sid, unsynced_only=True)
                ):
                    self.db.update_session(sid, state="synced", last_error=None)
                    result["sessions_synced"] += 1

            self._set_status("ok")
            result["status"] = "ok"
            return result
        except httpx.HTTPError as exc:
            logger.warning("Backend sync failed: %s", exc)
            self._set_status("offline_backoff", str(exc))
            result["status"] = "offline_backoff"
            result["error"] = str(exc)
            return result
        finally:
            if should_close:
                client.close()

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "sync_status": self.sync_status,
                "last_sync_at_utc": self.last_sync_at_utc,
                "last_error": self.last_error,
                "consecutive_failures": self._consecutive_failures,
            }

    def provision_with_account(
        self, server_url: str, email: str, password: str
    ) -> dict[str, Any]:
        """Register or re-pair this IoT device using an organizer/admin account (secrets not stored)."""
        cfg = self.config_store.get()
        cleaned_url = server_url.strip().rstrip("/")
        if not (cleaned_url.startswith("http://") or cleaned_url.startswith("https://")):
            raise IoTError("provision_failed", status_code=400, params={"detail": "Invalid URL"})

        verify, _ = _build_tls_options(
            verify_tls=cfg.verify_tls,
            ca_cert_path=cfg.ca_cert_path,
            client_cert_path=None,
            client_key_path=None,
        )
        client = (
            self._external_client
            if self._external_client is not None
            else httpx.Client(base_url=cleaned_url, verify=verify, timeout=20.0)
        )
        should_close = self._external_client is None
        try:
            login_resp = client.post(
                "/api/v1/auth/login",
                data={"username": email.strip(), "password": password},
            )
            if login_resp.status_code in (401, 403):
                raise IoTError("provision_auth_failed", status_code=401)
            login_resp.raise_for_status()
            access_token = login_resp.json()["access_token"]
            bearer = {"Authorization": f"Bearer {access_token}"}

            rotated = False
            reg_resp = client.post(
                "/api/v1/devices",
                headers=bearer,
                json={
                    "name": cfg.device_name,
                    "hardware_id": cfg.hardware_id,
                    "firmware_version": cfg.firmware_version,
                },
            )
            if reg_resp.status_code == 201:
                reg_data = reg_resp.json()
                device_id = str(reg_data["id"])
                device_token = str(reg_data["device_token"])
            elif reg_resp.status_code == 409:
                list_resp = client.get("/api/v1/devices", headers=bearer)
                list_resp.raise_for_status()
                match = next(
                    (d for d in list_resp.json() if d.get("hardware_id") == cfg.hardware_id),
                    None,
                )
                if match is None:
                    raise IoTError(
                        "provision_failed",
                        status_code=409,
                        params={"detail": "hardware_id belongs to another user"},
                    )
                device_id = str(match["id"])
                rot_resp = client.post(f"/api/v1/devices/{device_id}/rotate-token", headers=bearer)
                if rot_resp.status_code in (401, 403):
                    raise IoTError("provision_auth_failed", status_code=rot_resp.status_code)
                rot_resp.raise_for_status()
                device_token = str(rot_resp.json()["device_token"])
                rotated = True
            elif reg_resp.status_code in (401, 403):
                raise IoTError("provision_auth_failed", status_code=reg_resp.status_code)
            else:
                raise IoTError(
                    "provision_failed",
                    status_code=502,
                    params={"detail": f"HTTP {reg_resp.status_code}"},
                )

            self.config_store.update({"server_url": cleaned_url, "device_token": device_token})
            self._set_status("idle")
            heartbeat_ok = self.send_heartbeat()
            if heartbeat_ok:
                self._set_status("ok")
            return {
                "device_id": device_id,
                "hardware_id": cfg.hardware_id,
                "server_url": cleaned_url,
                "heartbeat_ok": heartbeat_ok,
                "rotated": rotated,
            }
        except IoTError:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise IoTError(
                "provision_failed",
                status_code=502,
                params={"detail": str(exc)},
            ) from exc
        finally:
            if should_close:
                client.close()


class SyncWorker:
    """Daemon thread driving periodic heartbeat and offline-queue synchronization."""

    def __init__(self, sync_client: BackendSyncClient) -> None:
        self.sync_client = sync_client
        self._stop_event = threading.Event()
        self._trigger_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="iot-sync-worker")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._trigger_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def trigger_now(self) -> None:
        self._trigger_event.set()

    def _run(self) -> None:
        last_heartbeat = 0.0
        while not self._stop_event.is_set():
            cfg = self.sync_client.config_store.get()
            now_mono = time.monotonic()
            if not cfg.offline_mode and cfg.device_token:
                if now_mono - last_heartbeat >= cfg.heartbeat_interval_sec:
                    self.sync_client.send_heartbeat()
                    last_heartbeat = now_mono
                if self.sync_client.sync_status != "auth_error" or self._trigger_event.is_set():
                    self.sync_client.sync_once()

            wait_sec = self.sync_client.next_backoff_sec()
            self._trigger_event.wait(timeout=wait_sec)
            self._trigger_event.clear()
