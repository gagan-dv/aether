from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import TokenClaims
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.workers import (
    AvailablePeerGpusResponse,
    MyWorkersResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerRegisterRequest,
    WorkerResponse,
    WorkerSharingUpdate,
)
from app.services.worker_service import (
    list_available_peer_gpus,
    list_my_workers,
    record_worker_heartbeat,
    register_worker,
    set_worker_sharing,
)

workers_router = APIRouter(prefix="/api/v1/workers", tags=["workers"])
gpus_router = APIRouter(prefix="/api/v1/gpus", tags=["gpus"])


@workers_router.post("/register", response_model=WorkerResponse)
async def register_local_worker(
    payload: WorkerRegisterRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> WorkerResponse:
    """Idempotently register or refresh an owned worker and its GPUs."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await register_worker(db, user, payload, timeout)


@workers_router.post("/{worker_id}/heartbeat", response_model=WorkerHeartbeatResponse)
async def heartbeat_worker(
    worker_id: UUID,
    payload: WorkerHeartbeatRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> WorkerHeartbeatResponse:
    """Update worker last_seen and live GPU metrics, returning authoritative sharing_enabled."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await record_worker_heartbeat(db, user, worker_id, payload, timeout)


@workers_router.patch("/{worker_id}/sharing", response_model=WorkerResponse)
async def toggle_worker_sharing(
    worker_id: UUID,
    payload: WorkerSharingUpdate,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> WorkerResponse:
    """Toggle sharing_enabled on an owned worker."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await set_worker_sharing(db, user, worker_id, payload.sharing_enabled, timeout)


@workers_router.get("/me", response_model=MyWorkersResponse)
async def get_my_workers(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> MyWorkersResponse:
    """Return the caller's registered workers and computed online/offline GPU status."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await list_my_workers(db, user, timeout)


@gpus_router.get("/available", response_model=AvailablePeerGpusResponse)
async def get_available_gpus(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> AvailablePeerGpusResponse:
    """Return online, sharing-enabled GPUs owned by accepted friends."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await list_available_peer_gpus(db, user, timeout)
