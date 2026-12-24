"""Protected local FastAPI server for Android companion app control, config, and simulator UI."""

from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.config import ConfigStore
from app.exceptions import IoTError
from app.hardware import HardwareController
from app.i18n import format_timecode, resolve_locale, t
from app.recorder import MeetingRecorder
from app.storage_db import LocalQueueDB
from app.sync_client import BackendSyncClient, SyncWorker

SIMULATOR_HTML_PATH = Path(__file__).resolve().parent / "static" / "simulator.html"


@dataclass
class IoTRuntime:
    """Groups IoT client subsystems for dependency injection into FastAPI and tests."""

    config_store: ConfigStore
    hardware: HardwareController
    db: LocalQueueDB
    recorder: MeetingRecorder
    sync_client: BackendSyncClient
    sync_worker: SyncWorker

    def close(self) -> None:
        self.sync_worker.stop()
        if self.recorder.status_snapshot()["state"] in ("recording", "paused"):
            try:
                self.recorder.stop_session()
            except IoTError:
                pass
        self.hardware.close()
        self.db.close()


def build_runtime(
    config_path: Path | str | None = None,
    *,
    start_worker: bool = True,
    apply_env: bool = True,
) -> IoTRuntime:
    """Construct complete IoT runtime from persistent configuration."""
    store = ConfigStore(config_path, apply_env=apply_env)
    cfg = store.get()
    cfg.data_path.mkdir(parents=True, exist_ok=True)
    hardware = HardwareController(
        mode=cfg.hardware_mode,
        button_pin=cfg.button_gpio_pin,
        led_pin=cfg.led_gpio_pin,
        debounce_ms=cfg.debounce_ms,
    )
    db = LocalQueueDB(cfg.data_path / "iot_queue.db")
    recorder = MeetingRecorder(store, hardware, db)
    recorder.recover_orphaned_chunks()
    sync_client = BackendSyncClient(store, db, recorder)
    sync_worker = SyncWorker(sync_client)
    if start_worker:
        sync_worker.start()
    return IoTRuntime(
        config_store=store,
        hardware=hardware,
        db=db,
        recorder=recorder,
        sync_client=sync_client,
        sync_worker=sync_worker,
    )


class SessionStartIn(BaseModel):
    title: str = Field(min_length=1, max_length=255, description="Назва зустрічі.")
    description: str | None = Field(default=None, description="Необов’язковий опис зустрічі.")
    language: Literal["uk", "en"] = Field(default="uk", description="Мова запису (uk або en).")
    consent_confirmed: bool = Field(default=False, description="Явна згода учасників (вимога LE-1). Якщо false — запис блокується (HTTP 422).")
    consent_method: Literal["gpio_button", "android_app"] = Field(default="android_app", description="Спосіб фіксації згоди: gpio_button або android_app.")
    participants: list[str] = Field(default_factory=list, description="Імена присутніх учасників у кімнаті.")


class MarkerIn(BaseModel):
    label: str | None = Field(default=None, max_length=255, description="Підпис важливого моменту (наприклад, «Узгодили бюджет»).")
    event_time_utc: datetime | None = Field(default=None, description="Час події у UTC (якщо не задано — береться поточний час пристрою).")


class TimeSyncIn(BaseModel):
    client_time_utc: datetime = Field(description="Точний час UTC зі смартфона для калібрування годинника Raspberry Pi (без RTC-батарейки).")


class ConfigImportIn(BaseModel):
    config: dict[str, Any] = Field(description="JSON-об’єкт із параметрами конфігурації пристрою.")


class ProvisionIn(BaseModel):
    server_url: str = Field(min_length=7, max_length=512, description="Адреса центрального сервера (наприклад, https://localhost).")
    email: str = Field(min_length=3, max_length=255, description="Email організатора або адміністратора (пароль і JWT на пристрої не зберігаються).")
    password: str = Field(min_length=1, max_length=128, description="Пароль для разової авторизації та отримання device_token.")


LOCAL_OPENAPI_TAGS = [
    {"name": "health", "description": "Перевірка готовності локального API IoT-пристрою."},
    {"name": "status", "description": "Стан плати, LED, MicroSD, VAD-метрики (ф. 2.1) та калібрування часу."},
    {"name": "recording", "description": "Старт (зі згодою LE-1), пауза, відновлення, мітки (ф. 2.4) та зупинка запису."},
    {"name": "hardware", "description": "Емуляція фізичної кнопки GPIO17 (коротке натискання та утримання 2 с)."},
    {"name": "queue", "description": "Локальна черга сесій SQLite (WAL) і завантаження WAV-блоків."},
    {"name": "sync", "description": "Ручний запуск синхронізації офлайн-черги з центральним сервером."},
    {"name": "config", "description": "Прив’язка пристрою, вибір мікрофона, налаштування, експорт/імпорт і ротація ключа."},
    {"name": "simulator", "description": "Вебконсоль локальної діагностики та симуляції пристрою."},
]


def create_local_app(runtime: IoTRuntime, *, manage_lifecycle: bool = True) -> FastAPI:
    """Create the local REST API application exposed on the Raspberry Pi LAN interface."""

    @asynccontextmanager
    async def _lifespan(_: FastAPI):
        yield
        if manage_lifecycle:
            runtime.close()

    app = FastAPI(
        title="VeriMeet IoT Local API",
        version="1.0.0",
        description=(
            "Захищений локальний REST API IoT-пристрою Raspberry Pi Zero 2 W "
            "для керування записом, отримання офлайн-файлів та налаштування клієнта."
        ),
        openapi_tags=LOCAL_OPENAPI_TAGS,
        lifespan=_lifespan,
    )

    @app.exception_handler(IoTError)
    def handle_iot_error(request: Request, exc: IoTError) -> JSONResponse:
        locale = resolve_locale(
            request.headers.get("Accept-Language"),
            fallback=runtime.config_store.get().locale,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error_code": exc.message_key,
                "detail": t(exc.message_key, locale, **exc.params),
            },
        )

    def require_local_key(
        x_local_api_key: str | None = Header(default=None, alias="X-Local-Api-Key"),
    ) -> None:
        expected = runtime.config_store.get().local_api_key
        if not x_local_api_key or not secrets.compare_digest(x_local_api_key, expected):
            raise IoTError("unauthorized_local", status_code=401)

    @app.get("/local/health", tags=["health"], summary="Перевірка стану IoT-клієнта")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "hardware_mode": runtime.hardware.mode,
            "state": runtime.recorder.status_snapshot()["state"],
        }

    @app.get("/simulator", response_class=HTMLResponse, tags=["simulator"], summary="Вебконсоль симулятора")
    def simulator_page() -> HTMLResponse:
        if SIMULATOR_HTML_PATH.is_file():
            return HTMLResponse(SIMULATOR_HTML_PATH.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>VeriMeet IoT Simulator UI missing</h1>", status_code=404)

    @app.get("/local/status", tags=["status"], dependencies=[Depends(require_local_key)], summary="Повний стан пристрою та VAD-метрики")
    def get_status(request: Request) -> dict[str, Any]:
        locale = resolve_locale(
            request.headers.get("Accept-Language"),
            fallback=runtime.config_store.get().locale,
        )
        snap = runtime.recorder.status_snapshot(locale_override=locale)
        snap["sync"] = runtime.sync_client.status_dict()
        return snap

    @app.post("/local/time-sync", tags=["status"], dependencies=[Depends(require_local_key)], summary="Калібрування годинника пристрою")
    def sync_time(payload: TimeSyncIn) -> dict[str, Any]:
        offset = runtime.recorder.set_clock_offset(payload.client_time_utc)
        return {"clock_offset_sec": offset, "device_time_utc": runtime.recorder.now_utc().isoformat()}

    @app.post("/local/session/start", tags=["recording"], dependencies=[Depends(require_local_key)], summary="Почати запис (із перевіркою LE-1 і BR-4)")
    def start_session(payload: SessionStartIn) -> dict[str, Any]:
        return runtime.recorder.start_session(
            title=payload.title,
            description=payload.description,
            language=payload.language,
            consent_confirmed=payload.consent_confirmed,
            consent_method=payload.consent_method,
            participants=payload.participants,
        )

    @app.post("/local/session/pause", tags=["recording"], dependencies=[Depends(require_local_key)], summary="Поставити запис на паузу")
    def pause_session() -> dict[str, Any]:
        return runtime.recorder.pause_session()

    @app.post("/local/session/resume", tags=["recording"], dependencies=[Depends(require_local_key)], summary="Відновити запис після паузи")
    def resume_session() -> dict[str, Any]:
        return runtime.recorder.resume_session()

    @app.post("/local/session/stop", tags=["recording"], dependencies=[Depends(require_local_key)], summary="Зупинити запис та поставити в чергу")
    def stop_session() -> dict[str, Any]:
        session = runtime.recorder.stop_session()
        runtime.sync_worker.trigger_now()
        return session

    @app.post("/local/button/press", tags=["hardware"], dependencies=[Depends(require_local_key)], summary="Емуляція кнопки GPIO17")
    def press_virtual_button(
        long_press: bool = Query(
            default=False,
            description="false — коротке натискання (старт / пауза / відновлення); true — утримання 2 с (завершення запису).",
        ),
    ) -> dict[str, Any]:
        if long_press:
            runtime.hardware.simulate_button_hold()
            runtime.sync_worker.trigger_now()
        else:
            runtime.hardware.simulate_button_press()
        return runtime.recorder.status_snapshot()

    @app.post("/local/session/markers", tags=["recording"], dependencies=[Depends(require_local_key)], summary="Додати мітку «Важливий момент» (ф. 2.4)")
    def add_marker(payload: MarkerIn) -> dict[str, Any]:
        return runtime.recorder.add_important_moment(
            label=payload.label,
            event_time_utc=payload.event_time_utc,
        )

    @app.get("/local/sessions", tags=["queue"], dependencies=[Depends(require_local_key)], summary="Локальна черга сесій (SQLite WAL)")
    def list_sessions(
        request: Request,
        sort_by: Literal["created_desc", "title_asc", "title_desc"] = Query(
            default="created_desc",
            description="Порядок сортування (title_asc / title_desc враховують українську абетку).",
        ),
    ) -> list[dict[str, Any]]:
        locale = resolve_locale(
            request.headers.get("Accept-Language"),
            fallback=runtime.config_store.get().locale,
        )
        items = runtime.db.list_sessions(sort_by=sort_by, locale=locale)
        for item in items:
            item["chunks"] = runtime.db.list_chunks(item["local_session_id"])
            markers = runtime.db.list_markers(item["local_session_id"])
            for m in markers:
                m["timecode"] = format_timecode(m["offset_sec"])
            item["markers"] = markers
            item["pauses"] = runtime.db.list_pauses(item["local_session_id"])
        return items

    @app.get(
        "/local/sessions/{local_session_id}/chunks/{chunk_index}/download",
        tags=["queue"],
        dependencies=[Depends(require_local_key)],
        summary="Завантажити локальний WAV-блок",
    )
    def download_chunk(local_session_id: str, chunk_index: int) -> FileResponse:
        if runtime.db.get_session(local_session_id) is None:
            raise IoTError("session_not_found", status_code=404)
        chunk = runtime.db.get_chunk(local_session_id, chunk_index)
        if chunk is None:
            raise IoTError("chunk_not_found", status_code=404)
        path = Path(chunk["file_path"])
        if not path.is_file():
            raise IoTError("chunk_not_found", status_code=404)
        return FileResponse(
            path=path,
            media_type="audio/wav",
            filename=f"{local_session_id}_chunk_{chunk_index}.wav",
            headers={"X-Checksum-SHA256": chunk["sha256"]},
        )

    @app.post("/local/sync/trigger", tags=["sync"], dependencies=[Depends(require_local_key)], summary="Запустити синхронізацію зараз")
    def trigger_sync() -> dict[str, Any]:
        result = runtime.sync_client.sync_once()
        runtime.sync_client.send_heartbeat()
        return result

    @app.post("/local/provision", tags=["config"], dependencies=[Depends(require_local_key)], summary="Швидка прив’язка пристрою до сервера")
    def provision_device(payload: ProvisionIn) -> dict[str, Any]:
        """Одноразово реєструє (або переприв’язує) пристрій під акаунтом організатора; пароль і JWT не зберігаються."""
        result = runtime.sync_client.provision_with_account(
            payload.server_url, payload.email, payload.password
        )
        runtime.sync_worker.trigger_now()
        return result

    @app.get("/local/audio-devices", tags=["config"], dependencies=[Depends(require_local_key)], summary="Список доступних мікрофонів")
    def list_audio_devices() -> list[dict[str, Any]]:
        """Повертає перелік аудіопристроїв вводу, доступних системі."""
        try:
            import sounddevice as sd

            default_in = sd.default.device[0] if isinstance(sd.default.device, (list, tuple)) else None
            return [
                {
                    "index": idx,
                    "name": str(info.get("name", f"Device {idx}")),
                    "default_samplerate": int(round(float(info.get("default_samplerate", 16000)))),
                    "is_default": idx == default_in,
                }
                for idx, info in enumerate(sd.query_devices())
                if info.get("max_input_channels", 0) > 0
            ]
        except Exception:
            return []

    @app.get("/local/config", tags=["config"], dependencies=[Depends(require_local_key)], summary="Переглянути конфігурацію (секрети замасковано)")
    def get_config() -> dict[str, Any]:
        return runtime.config_store.export_safe()

    @app.patch("/local/config", tags=["config"], dependencies=[Depends(require_local_key)], summary="Оновити параметри пристрою")
    def patch_config(payload: dict[str, Any]) -> dict[str, Any]:
        runtime.config_store.update(payload)
        return runtime.config_store.export_safe()

    @app.post("/local/config/reset", tags=["config"], dependencies=[Depends(require_local_key)], summary="Скинути налаштування до типових")
    def reset_config(
        preserve_identity: bool = Query(
            default=True,
            description="true — зберегти hardware_id і device_token; false — повне скидання.",
        ),
    ) -> dict[str, Any]:
        runtime.config_store.reset(preserve_identity=preserve_identity)
        return runtime.config_store.export_safe()

    @app.get("/local/config/export", tags=["config"], dependencies=[Depends(require_local_key)], summary="Експортувати конфігурацію (без секретів)")
    def export_config() -> dict[str, Any]:
        return {"config": runtime.config_store.export_safe()}

    @app.post("/local/config/import", tags=["config"], dependencies=[Depends(require_local_key)], summary="Імпортувати конфігурацію з JSON")
    def import_config(payload: ConfigImportIn) -> dict[str, Any]:
        runtime.config_store.import_config(payload.config)
        return runtime.config_store.export_safe()

    @app.post("/local/config/rotate-local-key", tags=["config"], dependencies=[Depends(require_local_key)], summary="Змінити локальний ключ X-Local-Api-Key")
    def rotate_local_key() -> dict[str, str]:
        new_key = runtime.config_store.rotate_local_api_key()
        return {"local_api_key": new_key}

    return app
