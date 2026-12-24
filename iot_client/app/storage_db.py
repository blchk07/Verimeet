"""Thread-safe local SQLite offline queue (WAL mode) for sessions, chunks, pauses, and markers."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from app.i18n import locale_sort_key


class LocalQueueDB:
    """Persists offline recording metadata and tracks synchronization state across restarts."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    local_session_id TEXT PRIMARY KEY,
                    remote_meeting_id TEXT,
                    title TEXT NOT NULL,
                    description TEXT,
                    language TEXT NOT NULL DEFAULT 'uk',
                    consent_method TEXT NOT NULL DEFAULT 'gpio_button',
                    led_on INTEGER NOT NULL DEFAULT 1,
                    participants_json TEXT NOT NULL DEFAULT '[]',
                    first_chunk_sha256 TEXT,
                    started_at_utc TEXT NOT NULL,
                    ended_at_utc TEXT,
                    state TEXT NOT NULL DEFAULT 'recording',
                    session_registered INTEGER NOT NULL DEFAULT 0,
                    finish_synced INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audio_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    local_session_id TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    file_path TEXT NOT NULL,
                    file_size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    duration_sec REAL NOT NULL,
                    sample_rate_hz INTEGER NOT NULL,
                    avg_rms_energy REAL NOT NULL,
                    snr_db REAL NOT NULL DEFAULT 0.0,
                    speech_ratio REAL NOT NULL DEFAULT 0.0,
                    quality_status TEXT NOT NULL DEFAULT 'good',
                    synced INTEGER NOT NULL DEFAULT 0,
                    sync_error TEXT,
                    UNIQUE(local_session_id, chunk_index),
                    FOREIGN KEY(local_session_id) REFERENCES sessions(local_session_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS pauses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    local_session_id TEXT NOT NULL,
                    paused_at_utc TEXT NOT NULL,
                    resumed_at_utc TEXT NOT NULL,
                    FOREIGN KEY(local_session_id) REFERENCES sessions(local_session_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS markers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    local_session_id TEXT NOT NULL,
                    event_time_utc TEXT NOT NULL,
                    offset_sec REAL NOT NULL,
                    label TEXT,
                    synced INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(local_session_id) REFERENCES sessions(local_session_id) ON DELETE CASCADE
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_session(
        self,
        *,
        local_session_id: str,
        title: str,
        description: str | None,
        language: str,
        consent_method: str,
        participants: list[str],
        started_at_utc: datetime,
    ) -> dict[str, Any]:
        iso_start = started_at_utc.isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    local_session_id, title, description, language, consent_method,
                    led_on, participants_json, started_at_utc, state, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, 'recording', ?)
                """,
                (
                    local_session_id,
                    title,
                    description,
                    language,
                    consent_method,
                    json.dumps(participants, ensure_ascii=False),
                    iso_start,
                    iso_start,
                ),
            )
            self._conn.commit()
        return self.get_session(local_session_id)  # type: ignore[return-value]

    def _row_to_session(self, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["participants"] = json.loads(data.pop("participants_json") or "[]")
        data["led_on"] = bool(data["led_on"])
        data["session_registered"] = bool(data["session_registered"])
        data["finish_synced"] = bool(data["finish_synced"])
        return data

    def get_session(self, local_session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE local_session_id = ?",
                (local_session_id,),
            ).fetchone()
            return self._row_to_session(row) if row is not None else None

    def list_sessions(
        self, *, sort_by: str = "created_desc", locale: str = "uk"
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sessions ORDER BY created_at_utc DESC"
            ).fetchall()
            sessions = []
            for row in rows:
                s = self._row_to_session(row)
                sid = s["local_session_id"]
                s["chunks_count"] = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM audio_chunks WHERE local_session_id = ?", (sid,)
                    ).fetchone()[0]
                )
                s["unsynced_chunks_count"] = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM audio_chunks WHERE local_session_id = ? AND synced = 0",
                        (sid,),
                    ).fetchone()[0]
                )
                s["pauses_count"] = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM pauses WHERE local_session_id = ?", (sid,)
                    ).fetchone()[0]
                )
                s["markers_count"] = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM markers WHERE local_session_id = ?", (sid,)
                    ).fetchone()[0]
                )
                sessions.append(s)

        if sort_by == "title_asc":
            sessions.sort(key=lambda s: locale_sort_key(s["title"], locale))
        elif sort_by == "title_desc":
            sessions.sort(key=lambda s: locale_sort_key(s["title"], locale), reverse=True)
        return sessions

    def update_session(self, local_session_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "remote_meeting_id",
            "first_chunk_sha256",
            "ended_at_utc",
            "state",
            "session_registered",
            "finish_synced",
            "last_error",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        cols = ", ".join(f"{k} = ?" for k in updates)
        params = [int(v) if isinstance(v, bool) else v for v in updates.values()]
        params.append(local_session_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE sessions SET {cols} WHERE local_session_id = ?",
                params,
            )
            self._conn.commit()

    def add_chunk(
        self,
        *,
        local_session_id: str,
        chunk_index: int,
        file_path: str,
        file_size_bytes: int,
        sha256: str,
        duration_sec: float,
        sample_rate_hz: int,
        avg_rms_energy: float,
        snr_db: float,
        speech_ratio: float,
        quality_status: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO audio_chunks (
                    local_session_id, chunk_index, file_path, file_size_bytes, sha256,
                    duration_sec, sample_rate_hz, avg_rms_energy, snr_db, speech_ratio, quality_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    local_session_id,
                    chunk_index,
                    file_path,
                    file_size_bytes,
                    sha256,
                    duration_sec,
                    sample_rate_hz,
                    avg_rms_energy,
                    snr_db,
                    speech_ratio,
                    quality_status,
                ),
            )
            if chunk_index == 0:
                self._conn.execute(
                    """
                    UPDATE sessions SET first_chunk_sha256 = COALESCE(first_chunk_sha256, ?)
                    WHERE local_session_id = ?
                    """,
                    (sha256, local_session_id),
                )
            self._conn.commit()

    def get_chunk(self, local_session_id: str, chunk_index: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE local_session_id = ? AND chunk_index = ?",
                (local_session_id, chunk_index),
            ).fetchone()
            return dict(row) if row is not None else None

    def list_chunks(self, local_session_id: str, *, unsynced_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM audio_chunks WHERE local_session_id = ?"
        if unsynced_only:
            query += " AND synced = 0"
        query += " ORDER BY chunk_index ASC"
        with self._lock:
            rows = self._conn.execute(query, (local_session_id,)).fetchall()
            return [dict(row) for row in rows]

    def mark_chunk_synced(self, chunk_id: int, *, error: str | None = None) -> None:
        with self._lock:
            if error is None:
                self._conn.execute(
                    "UPDATE audio_chunks SET synced = 1, sync_error = NULL WHERE id = ?",
                    (chunk_id,),
                )
            else:
                self._conn.execute(
                    "UPDATE audio_chunks SET sync_error = ? WHERE id = ?",
                    (error, chunk_id),
                )
            self._conn.commit()

    def add_pause(
        self, local_session_id: str, paused_at_utc: datetime, resumed_at_utc: datetime
    ) -> None:
        if resumed_at_utc <= paused_at_utc:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO pauses (local_session_id, paused_at_utc, resumed_at_utc) VALUES (?, ?, ?)",
                (local_session_id, paused_at_utc.isoformat(), resumed_at_utc.isoformat()),
            )
            self._conn.commit()

    def list_pauses(self, local_session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pauses WHERE local_session_id = ? ORDER BY paused_at_utc ASC",
                (local_session_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def add_marker(
        self,
        local_session_id: str,
        *,
        event_time_utc: datetime,
        offset_sec: float,
        label: str | None,
    ) -> dict[str, Any]:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO markers (local_session_id, event_time_utc, offset_sec, label)
                VALUES (?, ?, ?, ?)
                """,
                (local_session_id, event_time_utc.isoformat(), offset_sec, label),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM markers WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def list_markers(self, local_session_id: str, *, unsynced_only: bool = False) -> list[dict[str, Any]]:
        query = "SELECT * FROM markers WHERE local_session_id = ?"
        if unsynced_only:
            query += " AND synced = 0"
        query += " ORDER BY event_time_utc ASC"
        with self._lock:
            rows = self._conn.execute(query, (local_session_id,)).fetchall()
            return [dict(row) for row in rows]

    def mark_marker_synced(self, marker_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE markers SET synced = 1 WHERE id = ?", (marker_id,))
            self._conn.commit()

    def list_pending_sessions(self) -> list[dict[str, Any]]:
        """Return sessions that still need registration, chunk upload, finish, or marker sync."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM sessions
                WHERE state != 'synced'
                ORDER BY created_at_utc ASC
                """
            ).fetchall()
            return [self._row_to_session(row) for row in rows]

    def queue_summary(self) -> dict[str, int]:
        with self._lock:
            sessions_pending = int(
                self._conn.execute("SELECT COUNT(*) FROM sessions WHERE state != 'synced'").fetchone()[0]
            )
            chunks_pending = int(
                self._conn.execute("SELECT COUNT(*) FROM audio_chunks WHERE synced = 0").fetchone()[0]
            )
            markers_pending = int(
                self._conn.execute("SELECT COUNT(*) FROM markers WHERE synced = 0").fetchone()[0]
            )
            sessions_total = int(
                self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            )
        return {
            "sessions_total": sessions_total,
            "sessions_pending": sessions_pending,
            "chunks_pending": chunks_pending,
            "markers_pending": markers_pending,
        }
