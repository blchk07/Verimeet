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


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "REST API серверної частини програмної системи «VeriMeet» "
            "для перетворення записів зустрічей на перевірювані знання та завдання."
        ),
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
