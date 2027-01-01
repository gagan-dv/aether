import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import ipaddress
import logging

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.exceptions import AppServiceError
from app.routers.auth import router as auth_router
from app.routers.friends import router as friends_router
from app.routers.jobs import router as jobs_router
from app.routers.mesh import router as mesh_router
from app.routers.workers import gpus_router, workers_router
from app.schemas.auth import HealthResponse
from app.services.friend_service import expire_stale_friend_requests
from app.services.job_lifecycle import sweep_stale_jobs_and_workers
from app.services.lan_discovery import start_lan_discovery
from app.services.storage_service import (
    StorageServiceError,
    get_storage_service,
    reset_request_s3_origin,
    set_request_s3_origin,
)

logger = logging.getLogger("aether.control_plane")

_ALLOWED_FORWARDED_PROTOS = frozenset({"http", "https"})
_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _parse_trusted_proxy_networks(cidrs: list[str]) -> tuple[_IPNetwork, ...]:
    return tuple(ipaddress.ip_network(cidr, strict=False) for cidr in cidrs)


def _is_trusted_proxy(
    client_host: str | None,
    networks: tuple[_IPNetwork, ...],
) -> bool:
    if not client_host or not networks:
        return False
    try:
        addr = ipaddress.ip_address(client_host.strip("[]"))
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in net for net in networks)


def resolve_request_s3_origin(
    request: Request,
    trusted_networks: tuple[_IPNetwork, ...],
) -> tuple[str, str | None]:
    """Extract request scheme and host, honoring forwarded headers only from trusted proxies."""
    client_host = request.client.host if request.client else None
    request_scheme = request.url.scheme.lower()
    if _is_trusted_proxy(client_host, trusted_networks):
        host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        raw_proto = (
            (request.headers.get("x-forwarded-proto") or request_scheme)
            .split(",")[0]
            .strip()
            .lower()
        )
        proto = raw_proto if raw_proto in _ALLOWED_FORWARDED_PROTOS else request_scheme
        return proto, host
    return request_scheme, request.headers.get("host")


@asynccontextmanager
async def _app_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Ensure bucket CORS at startup and periodically sweep stale jobs/orphan artifacts."""
    settings = get_settings()
    storage = get_storage_service()
    try:
        await asyncio.to_thread(storage.ensure_bucket_exists)
    except (StorageServiceError, OSError) as exc:
        logger.warning("RustFS bucket/CORS startup check deferred: %s", exc)

    stop_event = asyncio.Event()
    app.state.shutdown_event = stop_event
    active_websockets: set[WebSocket] = app.state.active_websockets

    async def _sweeper_loop() -> None:
        session_factory = get_session_factory()
        interval = max(2, settings.job_sweeper_interval_seconds)
        while not stop_event.is_set():
            try:
                async with session_factory() as db:
                    await sweep_stale_jobs_and_workers(
                        db,
                        storage,
                        heartbeat_timeout_seconds=settings.worker_heartbeat_timeout_seconds,
                        worker_lost_grace_seconds=settings.worker_lost_grace_seconds,
                        approved_offline_grace_seconds=settings.approved_offline_grace_seconds,
                        abandoned_upload_ttl_seconds=settings.abandoned_upload_ttl_seconds,
                        job_approval_ttl_minutes=settings.job_approval_ttl_minutes,
                        artifact_retention_days=settings.artifact_retention_days,
                    )
                    await expire_stale_friend_requests(
                        db,
                        ttl_hours=settings.friend_request_ttl_hours,
                    )
            except (SQLAlchemyError, StorageServiceError, OSError) as exc:
                logger.warning("Background job staleness sweep failed: %s", exc)

            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except TimeoutError:
                continue

    sweeper_task = asyncio.create_task(_sweeper_loop(), name="aether-job-staleness-sweeper")
    app.state.sweeper_task = sweeper_task
    stop_discovery = None
    if settings.lan_discovery_enabled:
        stop_discovery = await start_lan_discovery(
            api_port=settings.api_port,
            discovery_port=settings.lan_discovery_port,
        )
    try:
        yield
    finally:
        if stop_discovery is not None:
            await stop_discovery()
        stop_event.set()
        if active_websockets:
            sockets = list(active_websockets)
            active_websockets.clear()

            async def _close_ws(ws: WebSocket) -> None:
                with suppress(WebSocketDisconnect, RuntimeError, OSError):
                    await ws.close(code=1001, reason="Server shutting down")

            with suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*(_close_ws(ws) for ws in sockets), return_exceptions=True),
                    timeout=5.0,
                )
        sweeper_task.cancel()
        with suppress(asyncio.CancelledError):
            await sweeper_task


def create_app() -> FastAPI:
    """Construct and configure the Aether FastAPI control-plane application."""
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=_app_lifespan,
    )
    app.state.active_websockets = set()
    app.state.shutdown_event = asyncio.Event()
    app.state.sweeper_task = None

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_origin_regex=settings.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    trusted_proxy_networks = _parse_trusted_proxy_networks(settings.trusted_proxy_cidrs)

    @app.middleware("http")
    async def bind_request_s3_origin(request: Request, call_next):
        forwarded_proto, forwarded_host = resolve_request_s3_origin(
            request,
            trusted_proxy_networks,
        )
        token = set_request_s3_origin(forwarded_proto, forwarded_host)
        try:
            return await call_next(request)
        finally:
            reset_request_s3_origin(token)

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
    app.include_router(mesh_router)
    app.include_router(workers_router)
    app.include_router(gpus_router)
    app.include_router(jobs_router)
    return app


app = create_app()
