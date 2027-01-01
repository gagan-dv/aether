from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import TokenClaims
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.jobs import WorkerJobClaimResponse
from app.schemas.workers import (
    AvailablePeerGpusResponse,
    MyWorkersResponse,
    PeerReachabilityResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerRegisterRequest,
    WorkerRegisterResponse,
    WorkerResponse,
    WorkerSharingUpdate,
)
from app.services.headscale_service import mint_headscale_preauth_key
from app.services.job_lifecycle import claim_next_worker_job
from app.services.storage_service import StorageService, get_storage_service
from app.services.worker_service import (
    list_available_peer_gpus,
    list_my_workers,
    probe_peer_reachability,
    record_worker_heartbeat,
    register_worker,
    set_worker_sharing,
)

workers_router = APIRouter(prefix="/api/v1/workers", tags=["workers"])
gpus_router = APIRouter(prefix="/api/v1/gpus", tags=["gpus"])


@workers_router.post("/register", response_model=WorkerRegisterResponse)
async def register_local_worker(
    payload: WorkerRegisterRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> WorkerRegisterResponse:
    """Idempotently register or refresh an owned worker, networking metadata, GPUs, and optional mesh key."""
    user, _claims = auth
    settings = get_settings()
    worker_resp = await register_worker(
        db,
        user,
        payload,
        settings.worker_heartbeat_timeout_seconds,
        storage=storage,
    )
    mesh_server: str | None = None
    mesh_key: str | None = None
    if payload.mesh_capable:
        mesh_server, mesh_key = await mint_headscale_preauth_key(
            headscale_url=settings.headscale_url,
            headscale_api_key=settings.headscale_api_key,
            headscale_user_id=settings.headscale_user_id,
            headscale_user=settings.headscale_user,
        )
    return WorkerRegisterResponse(
        **worker_resp.model_dump(),
        mesh_login_server=mesh_server,
        mesh_auth_key=mesh_key,
    )


@workers_router.post("/{worker_id}/heartbeat", response_model=WorkerHeartbeatResponse)
async def heartbeat_worker(
    worker_id: UUID,
    payload: WorkerHeartbeatRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> WorkerHeartbeatResponse:
    """Update worker last_seen, networking metadata, and live GPU metrics, returning authoritative sharing_enabled."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await record_worker_heartbeat(db, user, worker_id, payload, timeout, storage=storage)


@workers_router.patch("/{worker_id}/sharing", response_model=WorkerResponse)
async def toggle_worker_sharing(
    worker_id: UUID,
    payload: WorkerSharingUpdate,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> WorkerResponse:
    """Toggle sharing_enabled on an owned worker."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await set_worker_sharing(
        db,
        user,
        worker_id,
        payload.sharing_enabled,
        timeout,
        storage=storage,
    )


@workers_router.get("/me", response_model=MyWorkersResponse)
async def get_my_workers(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> MyWorkersResponse:
    """Return the caller's registered workers and computed online/offline GPU status."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await list_my_workers(db, user, timeout)


@workers_router.post("/{worker_id}/jobs/claim", response_model=WorkerJobClaimResponse)
async def claim_worker_job(
    worker_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> WorkerJobClaimResponse:
    """Atomically claim the next approved single-GPU job queued for this worker."""
    user, _claims = auth
    return await claim_next_worker_job(db, user, worker_id, storage=storage)


@gpus_router.get("/available", response_model=AvailablePeerGpusResponse)
async def get_available_gpus(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> AvailablePeerGpusResponse:
    """Return online, sharing-enabled GPUs owned by accepted friends."""
    user, _claims = auth
    timeout = get_settings().worker_heartbeat_timeout_seconds
    return await list_available_peer_gpus(db, user, timeout)


@gpus_router.get("/{worker_id}/reachability", response_model=PeerReachabilityResponse)
async def check_peer_gpu_reachability(
    worker_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> PeerReachabilityResponse:
    """Run a pre-flight TCP reachability check against an authorized peer worker's advertised host."""
    user, _claims = auth
    return await probe_peer_reachability(db, user, worker_id)
