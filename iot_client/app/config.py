"""Validated configuration schema and atomic JSON config store for the IoT client."""

from __future__ import annotations

import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.exceptions import IoTError

SECRET_FIELDS = ("device_token", "local_api_key")


def _validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {value}") from exc
    return value


def mask_secret(value: str) -> str:
    """Return masked representation of a secret token without exposing its full value."""
    if not value:
        return ""
    if len(value) <= 4:
        return "****"
    return f"****{value[-4:]}"


def _is_masked(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("****")


class IoTConfig(BaseModel):
    """Complete runtime configuration for the Raspberry Pi Zero 2 W recorder node."""

    model_config = ConfigDict(extra="ignore")

    # Identity and central server connection
    device_name: str = Field(default="VeriMeet RPi Zero 2 W", min_length=2, max_length=120)
    hardware_id: str = Field(default="rpi-z2w-001", min_length=3, max_length=100)
    firmware_version: str = Field(default="1.0.0", min_length=1, max_length=32)
    server_url: str = Field(default="http://127.0.0.1:8000", min_length=7, max_length=512)
    device_token: str = Field(default="", max_length=256)
    verify_tls: bool = True
    ca_cert_path: str | None = None
    client_cert_path: str | None = None
    client_key_path: str | None = None

    # Local API for Android companion app
    local_api_host: str = Field(default="127.0.0.1", min_length=1, max_length=128)
    local_api_port: int = Field(default=8080, ge=1024, le=65535)
    local_api_key: str = Field(default="verimeet-local-dev-key", min_length=8, max_length=256)
    local_tls_cert_path: str | None = None
    local_tls_key_path: str | None = None

    # Hardware GPIO abstraction
    hardware_mode: Literal["simulated", "rpi_gpio"] = "simulated"
    button_gpio_pin: int = Field(default=17, ge=0, le=27)
    led_gpio_pin: int = Field(default=27, ge=0, le=27)
    debounce_ms: int = Field(default=50, ge=10, le=1000)

    # Audio capture and RMS/VAD parameters (MF-2, BR-2)
    audio_source: Literal["microphone", "wav_file", "synthetic"] = "synthetic"
    input_device_index: int | None = Field(default=None, ge=0)
    wav_input_path: str | None = None
    sample_rate_hz: int = Field(default=16000, ge=8000, le=48000)
    channels: int = Field(default=1, ge=1, le=1)
    frame_ms: int = Field(default=20, ge=10, le=50)
    vad_base_threshold: float = Field(default=0.02, gt=0.0, le=1.0)
    vad_noise_multiplier: float = Field(default=1.5, ge=1.0, le=5.0)
    chunk_duration_sec: int = Field(default=30, ge=2, le=300)
    auto_pause_silence_sec: float = Field(default=0.0, ge=0.0, le=300.0)

    # Storage and offline sync queue (BR-4, MF-9)
    data_dir: str = Field(default="iot_data", min_length=1, max_length=512)
    min_free_storage_mb: int = Field(default=500, ge=10, le=102400)
    simulated_free_storage_mb: int | None = Field(default=None, ge=0, le=1024000)
    heartbeat_interval_sec: int = Field(default=30, ge=5, le=3600)
    sync_interval_sec: int = Field(default=10, ge=1, le=600)
    max_backoff_sec: int = Field(default=300, ge=5, le=3600)
    offline_mode: bool = False

    # Localization and internationalization
    locale: Literal["uk", "en"] = "uk"
    timezone: str = Field(default="Europe/Kyiv", max_length=64)
    unit_system: Literal["metric", "imperial"] = "metric"

    @field_validator("server_url")
    @classmethod
    def check_server_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError("server_url must start with http:// or https://")
        return cleaned

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, value: str) -> str:
        return _validate_timezone(value.strip())

    @field_validator("auto_pause_silence_sec")
    @classmethod
    def check_auto_pause(cls, value: float) -> float:
        if 0.0 < value < 5.0:
            raise ValueError("auto_pause_silence_sec must be 0 (disabled) or >= 5.0 seconds")
        return value

    @model_validator(mode="after")
    def check_distinct_pins(self) -> "IoTConfig":
        if self.button_gpio_pin == self.led_gpio_pin:
            raise ValueError("button_gpio_pin and led_gpio_pin must be different")
        return self

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()


_ENV_MAP: dict[str, str] = {
    "VERIMEET_IOT_DEVICE_NAME": "device_name",
    "VERIMEET_IOT_HARDWARE_ID": "hardware_id",
    "VERIMEET_IOT_FIRMWARE_VERSION": "firmware_version",
    "VERIMEET_IOT_SERVER_URL": "server_url",
    "VERIMEET_IOT_DEVICE_TOKEN": "device_token",
    "VERIMEET_IOT_VERIFY_TLS": "verify_tls",
    "VERIMEET_IOT_CA_CERT_PATH": "ca_cert_path",
    "VERIMEET_IOT_CLIENT_CERT_PATH": "client_cert_path",
    "VERIMEET_IOT_CLIENT_KEY_PATH": "client_key_path",
    "VERIMEET_IOT_LOCAL_API_HOST": "local_api_host",
    "VERIMEET_IOT_LOCAL_API_PORT": "local_api_port",
    "VERIMEET_IOT_LOCAL_API_KEY": "local_api_key",
    "VERIMEET_IOT_HARDWARE_MODE": "hardware_mode",
    "VERIMEET_IOT_BUTTON_PIN": "button_gpio_pin",
    "VERIMEET_IOT_LED_PIN": "led_gpio_pin",
    "VERIMEET_IOT_AUDIO_SOURCE": "audio_source",
    "VERIMEET_IOT_WAV_INPUT_PATH": "wav_input_path",
    "VERIMEET_IOT_SAMPLE_RATE_HZ": "sample_rate_hz",
    "VERIMEET_IOT_FRAME_MS": "frame_ms",
    "VERIMEET_IOT_VAD_THRESHOLD": "vad_base_threshold",
    "VERIMEET_IOT_CHUNK_DURATION_SEC": "chunk_duration_sec",
    "VERIMEET_IOT_AUTO_PAUSE_SILENCE_SEC": "auto_pause_silence_sec",
    "VERIMEET_IOT_DATA_DIR": "data_dir",
    "VERIMEET_IOT_MIN_FREE_STORAGE_MB": "min_free_storage_mb",
    "VERIMEET_IOT_HEARTBEAT_INTERVAL_SEC": "heartbeat_interval_sec",
    "VERIMEET_IOT_SYNC_INTERVAL_SEC": "sync_interval_sec",
    "VERIMEET_IOT_OFFLINE_MODE": "offline_mode",
    "VERIMEET_IOT_LOCALE": "locale",
    "VERIMEET_IOT_TIMEZONE": "timezone",
    "VERIMEET_IOT_UNIT_SYSTEM": "unit_system",
}


def _env_overrides() -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for env_key, field_name in _ENV_MAP.items():
        raw = os.environ.get(env_key)
        if raw is not None and raw != "":
            overrides[field_name] = raw
    return overrides


class ConfigStore:
    """Thread-safe JSON configuration persistence with validation and secret masking."""

    def __init__(self, path: Path | str | None = None, *, apply_env: bool = True) -> None:
        self.path = Path(path or os.environ.get("VERIMEET_IOT_CONFIG_PATH", "iot_data/device_config.json"))
        self._lock = threading.RLock()
        self._config = self._load(apply_env=apply_env)

    def _load(self, *, apply_env: bool) -> IoTConfig:
        data: dict[str, Any] = {}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except (OSError, ValueError):
                pass
        if apply_env:
            data.update(_env_overrides())
        try:
            return IoTConfig.model_validate(data)
        except ValidationError:
            return IoTConfig()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        payload = json.dumps(self._config.model_dump(mode="json"), ensure_ascii=False, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        tmp_path.replace(self.path)

    def get(self) -> IoTConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def update(self, patch: dict[str, Any]) -> IoTConfig:
        """Validate and persist a partial configuration update."""
        with self._lock:
            merged = self._config.model_dump(mode="json")
            for key, value in patch.items():
                if key not in IoTConfig.model_fields:
                    raise IoTError("invalid_config", status_code=422, params={"field": key})
                if key in SECRET_FIELDS and _is_masked(value):
                    continue
                merged[key] = value
            try:
                validated = IoTConfig.model_validate(merged)
            except ValidationError as exc:
                loc = exc.errors()[0].get("loc") or ("config",)
                raise IoTError(
                    "invalid_config",
                    status_code=422,
                    params={"field": str(loc[0])},
                ) from exc
            self._config = validated
            self._save_locked()
            return self._config.model_copy(deep=True)

    def reset(self, *, preserve_identity: bool = True) -> IoTConfig:
        """Reset settings to defaults, optionally preserving device identity and tokens."""
        with self._lock:
            defaults = IoTConfig().model_dump(mode="json")
            if preserve_identity:
                for key in ("device_name", "hardware_id", "server_url", "device_token", "local_api_key", "data_dir"):
                    defaults[key] = getattr(self._config, key)
            self._config = IoTConfig.model_validate(defaults)
            self._save_locked()
            return self._config.model_copy(deep=True)

    def export_safe(self) -> dict[str, Any]:
        """Return configuration dict with secrets masked for API inspection and export."""
        with self._lock:
            data = self._config.model_dump(mode="json")
            data["has_device_token"] = bool(self._config.device_token)
            for key in SECRET_FIELDS:
                data[key] = mask_secret(str(data.get(key, "")))
            return data

    def import_config(self, payload: dict[str, Any]) -> IoTConfig:
        """Validate and apply an imported configuration while keeping secrets when masked."""
        cleaned = {k: v for k, v in payload.items() if k != "has_device_token"}
        with self._lock:
            merged = self._config.model_dump(mode="json")
            for key, value in cleaned.items():
                if key not in IoTConfig.model_fields:
                    continue
                if key in SECRET_FIELDS and (value is None or value == "" or _is_masked(value)):
                    continue
                merged[key] = value
            try:
                validated = IoTConfig.model_validate(merged)
            except ValidationError as exc:
                loc = exc.errors()[0].get("loc") or ("config",)
                raise IoTError(
                    "invalid_config",
                    status_code=422,
                    params={"field": str(loc[0])},
                ) from exc
            self._config = validated
            self._save_locked()
            return self._config.model_copy(deep=True)

    def rotate_local_api_key(self) -> str:
        """Generate and persist a new X-Local-Api-Key for companion app access."""
        new_key = f"vm_{secrets.token_urlsafe(24)}"
        self.update({"local_api_key": new_key})
        return new_key
