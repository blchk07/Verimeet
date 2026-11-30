from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError, NotFoundError, UnprocessableError
from app.models.system import AuditLog, SystemSetting
from app.models.user import User

DEFAULT_SETTINGS: dict[str, tuple[dict[str, Any], str]] = {
    "priority_weights": (
        {"w1": 0.4, "w2": 0.4, "w3": 0.2},
        "Default weights for task priority formula S = w1*C + w2*U + w3*B",
    ),
    "vad_rms_threshold": (
        {"threshold": 0.02, "frame_ms": 20},
        "Adaptive RMS energy VAD threshold and frame window in milliseconds",
    ),
    "upload_limits": (
        {"max_audio_mb": 200, "max_photo_mb": 20},
        "Maximum upload file sizes for audio chunks and whiteboard photos",
    ),
    "rag_config": (
        {
            "top_k": 5,
            "min_similarity": 0.15,
            "marker_proximity_sec": 15.0,
            "llm_temperature": 0.15,
        },
        "RAG retrieval top-k, cosine threshold, marker proximity window, and LLM temperature",
    ),
}


def ensure_default_settings(db: Session) -> None:
    """Insert missing default rows into system_settings idempotently."""
    existing_keys = set(db.scalars(select(SystemSetting.key)))
    added = False
    for key, (value, description) in DEFAULT_SETTINGS.items():
        if key not in existing_keys:
            db.add(SystemSetting(key=key, value=dict(value), description=description))
            added = True
    if added:
        try:
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise AppError("db_error", status_code=500) from exc


def get_setting_value(db: Session, key: str) -> dict[str, Any]:
    """Return setting value dict from DB or fallback to canonical default."""
    row = db.get(SystemSetting, key)
    if row is not None and isinstance(row.value, dict):
        return dict(row.value)
    if key in DEFAULT_SETTINGS:
        return dict(DEFAULT_SETTINGS[key][0])
    raise NotFoundError("setting_not_found")


def get_priority_weights(db: Session) -> tuple[float, float, float]:
    """Return (w1, w2, w3) weights for task priority formula (2.2)."""
    val = get_setting_value(db, "priority_weights")
    return float(val.get("w1", 0.4)), float(val.get("w2", 0.4)), float(val.get("w3", 0.2))


def get_vad_config(db: Session) -> tuple[float, int]:
    """Return (threshold, frame_ms) for RMS energy VAD (formula 2.1)."""
    val = get_setting_value(db, "vad_rms_threshold")
    return float(val.get("threshold", 0.02)), int(val.get("frame_ms", 20))


def get_upload_limits(db: Session) -> tuple[int, int]:
    """Return (max_audio_bytes, max_photo_bytes) configured in system_settings."""
    row = db.get(SystemSetting, "upload_limits")
    if row is not None and isinstance(row.value, dict):
        max_audio = int(row.value.get("max_audio_mb", 200)) * 1024 * 1024
        max_photo = int(row.value.get("max_photo_mb", 20)) * 1024 * 1024
        return max_audio, max_photo
    return settings.max_audio_bytes, settings.max_photo_bytes


def get_rag_config(db: Session) -> dict[str, float | int]:
    """Return RAG and marker proximity configuration."""
    val = get_setting_value(db, "rag_config")
    return {
        "top_k": int(val.get("top_k", 5)),
        "min_similarity": float(val.get("min_similarity", 0.15)),
        "marker_proximity_sec": float(val.get("marker_proximity_sec", 15.0)),
        "llm_temperature": float(val.get("llm_temperature", 0.15)),
    }


def list_settings(db: Session) -> list[SystemSetting]:
    """Return all system settings ordered by key."""
    ensure_default_settings(db)
    return list(db.scalars(select(SystemSetting).order_by(SystemSetting.key.asc())))


def _validate_setting_payload(key: str, value: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise UnprocessableError("invalid_setting_value")

    if key == "priority_weights":
        try:
            w1 = float(value["w1"])
            w2 = float(value["w2"])
            w3 = float(value["w3"])
        except (KeyError, TypeError, ValueError) as exc:
            raise UnprocessableError("invalid_setting_value") from exc
        if any(w < 0.0 or w > 1.0 for w in (w1, w2, w3)):
            raise UnprocessableError("invalid_setting_value")
        if abs((w1 + w2 + w3) - 1.0) > 1e-6:
            raise UnprocessableError("invalid_setting_value")
        return {"w1": round(w1, 4), "w2": round(w2, 4), "w3": round(w3, 4)}

    if key == "vad_rms_threshold":
        try:
            threshold = float(value["threshold"])
            frame_ms = int(value["frame_ms"])
        except (KeyError, TypeError, ValueError) as exc:
            raise UnprocessableError("invalid_setting_value") from exc
        if not (0.0 < threshold <= 1.0) or not (10 <= frame_ms <= 50):
            raise UnprocessableError("invalid_setting_value")
        return {"threshold": round(threshold, 6), "frame_ms": frame_ms}

    if key == "upload_limits":
        try:
            max_audio_mb = int(value["max_audio_mb"])
            max_photo_mb = int(value["max_photo_mb"])
        except (KeyError, TypeError, ValueError) as exc:
            raise UnprocessableError("invalid_setting_value") from exc
        if not (1 <= max_audio_mb <= 2048) or not (1 <= max_photo_mb <= 100):
            raise UnprocessableError("invalid_setting_value")
        return {"max_audio_mb": max_audio_mb, "max_photo_mb": max_photo_mb}

    if key == "rag_config":
        try:
            top_k = int(value["top_k"])
            min_sim = float(value["min_similarity"])
            proximity = float(value["marker_proximity_sec"])
            temp = float(value["llm_temperature"])
        except (KeyError, TypeError, ValueError) as exc:
            raise UnprocessableError("invalid_setting_value") from exc
        if (
            not (1 <= top_k <= 20)
            or not (0.0 <= min_sim <= 1.0)
            or not (0.0 <= proximity <= 120.0)
            or not (0.0 <= temp <= 1.0)
        ):
            raise UnprocessableError("invalid_setting_value")
        return {
            "top_k": top_k,
            "min_similarity": round(min_sim, 4),
            "marker_proximity_sec": round(proximity, 2),
            "llm_temperature": round(temp, 3),
        }

    raise NotFoundError("setting_not_found")


def update_setting(
    db: Session,
    key: str,
    value: dict[str, Any],
    actor_user: User,
    *,
    description: str | None = None,
) -> tuple[SystemSetting, int]:
    """Validate and update a system setting, returning (setting, recalculated_tasks_count)."""
    normalized = _validate_setting_payload(key, value)
    row = db.get(SystemSetting, key)
    if row is None:
        default_desc = DEFAULT_SETTINGS.get(key, ({}, None))[1]
        row = SystemSetting(key=key, value=normalized, description=description or default_desc)
    else:
        row.value = normalized
        if description is not None:
            row.description = description

    try:
        db.add(row)
        db.add(
            AuditLog(
                user_id=actor_user.id,
                action="admin.setting_update",
                entity_type="system_setting",
                details={"key": key, "value": normalized},
            )
        )
        db.commit()
        db.refresh(row)
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    recalculated = 0
    if key == "priority_weights":
        from app.services import priority_service

        recalculated = priority_service.recalculate_all_tasks(db)

    return row, recalculated
