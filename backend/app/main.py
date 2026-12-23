from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1 import (
    admin,
    analytics,
    audio,
    auth,
    consents,
    devices,
    health,
    markers,
    meetings,
    processing,
    summaries,
    tasks,
    transcripts,
    users,
)
from app.core.config import settings
from app.core.exceptions import AppError
from app.core.i18n import resolve_locale, t


@asynccontextmanager
async def _lifespan(_: FastAPI):
    if settings.bootstrap_admin_email and settings.bootstrap_admin_password:
        from app.cli import seed_admin

        seed_admin(settings.bootstrap_admin_email, settings.bootstrap_admin_password)
    yield


OPENAPI_TAGS = [
    {"name": "health", "description": "Перевірка стану сервера та з’єднання з PostgreSQL."},
    {"name": "auth", "description": "Реєстрація та вхід користувачів (JWT Bearer токен)."},
    {"name": "users", "description": "Профіль поточного користувача, локалізація та GDPR-експорт даних."},
    {"name": "iot-devices", "description": "Реєстрація, перегляд, ротація токена та керування пристроями Raspberry Pi."},
    {"name": "iot-device-agent", "description": "Службові методи для самого IoT-пристрою (авторизація через X-Device-Token)."},
    {"name": "meetings", "description": "Створення, перегляд, оновлення, надання доступу та повне видалення зустрічей."},
    {"name": "consents", "description": "Журнал явної згоди на аудіозапис (перевірка ввімкненого світлодіода LE-1)."},
    {"name": "audio", "description": "Завантаження WAV-чанків із перевіркою SHA-256, VAD-аналіз та потокове прослуховування."},
    {"name": "transcripts", "description": "Збереження, перегляд і ручне редагування транскриптів із таймкодами."},
    {"name": "search", "description": "Повнотекстовий, семантичний (pgvector) пошук та RAG-відповіді з цитатами."},
    {"name": "summaries", "description": "Підсумки зустрічей (ключові тези, рішення, відкриті питання) з прив’язкою до часу."},
    {"name": "tasks", "description": "Виділені доручення, призначення виконавців, пріоритет (ф. 2.2) та погодження."},
    {"name": "markers", "description": "Мітки «Важливий момент», фото дошки та таймлайн із урахуванням пауз (ф. 2.4)."},
    {"name": "processing", "description": "Пакетна обробка зустрічі: VAD, ASR (Whisper), індексація, резюме і задачі."},
    {"name": "analytics-and-export", "description": "Статистика зустрічі (темп мовлення, чистий час дискусії, щільність завдань) та експорт."},
    {"name": "administration", "description": "Адміністрування: користувачі, налаштування формул, бекапи, експорт і PKI-сертифікати."},
]


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "REST API серверної частини програмної системи «VeriMeet» "
            "для перетворення записів зустрічей на перевірювані знання та завдання."
        ),
        openapi_tags=OPENAPI_TAGS,
        lifespan=_lifespan,
    )

    cors_origins = settings.cors_origins_list
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials="*" not in cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.exception_handler(AppError)
    def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        locale = resolve_locale(request.headers.get("Accept-Language"))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error_code": exc.message_key,
                "detail": t(exc.message_key, locale, **exc.params),
            },
        )

    prefix = settings.api_v1_prefix
    application.include_router(health.router, prefix=prefix)
    application.include_router(auth.router, prefix=prefix)
    application.include_router(users.router, prefix=prefix)
    application.include_router(devices.user_devices_router, prefix=prefix)
    application.include_router(devices.device_agent_router, prefix=prefix)
    application.include_router(meetings.router, prefix=prefix)
    application.include_router(consents.router, prefix=prefix)
    application.include_router(audio.router, prefix=prefix)
    application.include_router(transcripts.router, prefix=prefix)
    application.include_router(transcripts.search_router, prefix=prefix)
    application.include_router(summaries.router, prefix=prefix)
    application.include_router(tasks.router, prefix=prefix)
    application.include_router(markers.router, prefix=prefix)
    application.include_router(processing.router, prefix=prefix)
    application.include_router(analytics.router, prefix=prefix)
    application.include_router(admin.router, prefix=prefix)

    return application


app = create_app()
