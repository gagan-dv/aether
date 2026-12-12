from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.exceptions import AppServiceError
from app.routers.auth import router as auth_router
from app.routers.friends import router as friends_router
from app.routers.jobs import router as jobs_router
from app.routers.workers import gpus_router, workers_router
from app.schemas.auth import HealthResponse


def create_app() -> FastAPI:
    """Construct and configure the Aether FastAPI control-plane application."""
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AppServiceError)
    async def handle_app_service_error(
        _request: Request,
        exc: AppServiceError,
    ) -> JSONResponse:
        content: dict[str, str] = {
            "detail": exc.message,
            "code": exc.code,
        }
        if exc.field is not None:
            content["field"] = exc.field
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", service="aether-control-plane")

    app.include_router(auth_router)
    app.include_router(friends_router)
    app.include_router(workers_router)
    app.include_router(gpus_router)
    app.include_router(jobs_router)
    return app


app = create_app()
