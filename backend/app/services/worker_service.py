import asyncio
from datetime import UTC, datetime, timedelta
import ipaddress
import time
from uuid import UUID

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
from app.models.friendship import Friendship
from app.models.gpu_device import GpuDevice
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.services.job_state_machine import job_transaction
from app.services.job_validation import is_worker_online
from app.services.storage_service import StorageService
from app.schemas.workers import (
    AvailablePeerGpuResponse,
    AvailablePeerGpusResponse,
    GpuDeviceResponse,
    GpuDeviceStatus,
    MyWorkersResponse,
    PeerNetworkClass,
    PeerReachabilityResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerRegisterRequest,
    WorkerResponse,
)

_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def classify_peer_network(host: str | None) -> PeerNetworkClass:
    """Classify a peer host into Tailscale Mesh, LAN, or WAN."""
    if not host:
        return "lan"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        lowered = host.lower()
        if lowered.endswith(".ts.net"):
            return "tailscale"
        if lowered in {"localhost"} or lowered.endswith(".local"):
            return "lan"
        return "wan"
    if (ip.version == 4 and ip in _TAILSCALE_V4) or (ip.version == 6 and ip in _TAILSCALE_V6):
        return "tailscale"
    if ip.is_private or ip.is_loopback or ip.is_link_local:
        return "lan"
    return "wan"


class WorkerServiceError(AppServiceError):
    """Domain error raised during worker registration, heartbeats, and sharing updates."""


def _to_gpu_response(
    gpu: GpuDevice,
    *,
    worker_online: bool,
) -> GpuDeviceResponse:
    effective_status: GpuDeviceStatus = (
        gpu.status if worker_online else "offline"  # type: ignore[assignment]
    )
    return GpuDeviceResponse(
        gpu_id=str(gpu.gpu_id),
        worker_id=str(gpu.worker_id),
        gpu_name=gpu.gpu_name,
        total_vram_mb=gpu.total_vram_mb,
        available_vram_mb=gpu.available_vram_mb,
        utilization_percent=gpu.utilization_percent,
        temperature_c=gpu.temperature_c,
        compute_capability=gpu.compute_capability,
        status=effective_status,
    )


def _to_worker_response(
    worker: Worker,
    gpus: list[GpuDevice],
    *,
    now: datetime,
    timeout_seconds: int,
) -> WorkerResponse:
    online = is_worker_online(worker, now, timeout_seconds)
    return WorkerResponse(
        worker_id=str(worker.worker_id),
        owner_user_id=str(worker.owner_user_id),
        worker_name=worker.worker_name,
        hostname=worker.hostname,
        status="online" if online else "offline",
        sharing_enabled=worker.sharing_enabled,
        last_seen=worker.last_seen,
        cuda_version=worker.cuda_version,
        driver_version=worker.driver_version,
        pytorch_version=worker.pytorch_version,
        cuda_runtime_version=worker.cuda_runtime_version,
        listen_port=worker.listen_port,
        advertised_host=worker.advertised_host,
        ddp_interface=worker.ddp_interface,
        gpus=[_to_gpu_response(gpu, worker_online=online) for gpu in gpus],
    )


async def _load_worker_gpus(db: AsyncSession, worker_id: UUID) -> list[GpuDevice]:
    return list(
        (
            await db.scalars(
                select(GpuDevice)
                .where(GpuDevice.worker_id == worker_id)
                .order_by(GpuDevice.gpu_id.asc())
            )
        ).all()
    )


async def get_owned_worker(
    db: AsyncSession,
    worker_id: UUID,
    owner_user_id: UUID,
    *,
    for_update: bool = True,
) -> Worker:
    """Load an owned worker row, optionally locking it FOR UPDATE."""
    stmt = select(Worker).where(Worker.worker_id == worker_id)
    if for_update:
        stmt = stmt.with_for_update()
    worker = await db.scalar(stmt)
    if worker is None:
        raise WorkerServiceError(
            status_code=404,
            message="Worker not found.",
            code="WORKER_NOT_FOUND",
        )
    if worker.owner_user_id != owner_user_id:
        raise WorkerServiceError(
            status_code=403,
            message="You do not own this worker.",
            code="FORBIDDEN",
        )
    return worker


async def _sync_registered_gpus(
    db: AsyncSession,
    worker: Worker,
    payload: WorkerRegisterRequest,
) -> list[GpuDevice]:
    existing_gpus = await _load_worker_gpus(db, worker.worker_id)
    incoming_names = [item.gpu_name.strip() for item in payload.gpu_devices]
    existing_names = [gpu.gpu_name for gpu in existing_gpus]

    if existing_gpus and len(existing_gpus) == len(incoming_names) and existing_names == incoming_names:
        for gpu, item in zip(existing_gpus, payload.gpu_devices, strict=True):
            gpu.total_vram_mb = item.total_vram_mb
            gpu.available_vram_mb = item.available_vram_mb
            gpu.utilization_percent = item.utilization_percent
            gpu.temperature_c = item.temperature_c
            if item.compute_capability is not None:
                gpu.compute_capability = _clean_optional_text(item.compute_capability)
            gpu.status = item.status
        return existing_gpus

    if existing_gpus:
        await db.execute(delete(GpuDevice).where(GpuDevice.worker_id == worker.worker_id))

    created: list[GpuDevice] = []
    for item in payload.gpu_devices:
        clean_gpu_name = item.gpu_name.strip()
        if not clean_gpu_name:
            raise WorkerServiceError(
                status_code=422,
                message="GPU device name cannot be blank.",
                code="VALIDATION_ERROR",
                field="gpu_devices",
            )
        gpu = GpuDevice(
            worker_id=worker.worker_id,
            gpu_name=clean_gpu_name,
            total_vram_mb=item.total_vram_mb,
            available_vram_mb=item.available_vram_mb,
            utilization_percent=item.utilization_percent,
            temperature_c=item.temperature_c,
            compute_capability=_clean_optional_text(item.compute_capability),
            status=item.status,
        )
        db.add(gpu)
        created.append(gpu)
    return created


async def register_worker(
    db: AsyncSession,
    current_user: User,
    payload: WorkerRegisterRequest,
    timeout_seconds: int,
    *,
    storage: StorageService | None = None,
) -> WorkerResponse:
    """Idempotently register or refresh a worker and its attached GPU devices."""
    worker_name = payload.worker_name.strip()
    hostname = payload.hostname.strip()
    if not worker_name or not hostname:
        raise WorkerServiceError(
            status_code=422,
            message="worker_name and hostname cannot be blank.",
            code="VALIDATION_ERROR",
        )

    now = datetime.now(UTC)

    for attempt in range(2):
        existing = await db.scalar(
            select(Worker)
            .where(
                Worker.owner_user_id == current_user.user_id,
                Worker.worker_name == worker_name,
                Worker.hostname == hostname,
            )
            .with_for_update()
        )
        if existing is not None:
            existing.status = "online"
            existing.last_seen = now
            if payload.cuda_version is not None:
                existing.cuda_version = _clean_optional_text(payload.cuda_version)
            if payload.driver_version is not None:
                existing.driver_version = _clean_optional_text(payload.driver_version)
            if payload.pytorch_version is not None:
                existing.pytorch_version = _clean_optional_text(payload.pytorch_version)
            if payload.cuda_runtime_version is not None:
                existing.cuda_runtime_version = _clean_optional_text(payload.cuda_runtime_version)
            if payload.listen_port is not None:
                existing.listen_port = payload.listen_port
            existing.advertised_host = payload.advertised_host or "127.0.0.1"
            existing.ddp_interface = payload.ddp_interface
            gpus = await _sync_registered_gpus(db, existing, payload)
            async with job_transaction(db, storage) as tx:
                await tx.reconcile_worker_jobs(
                    existing,
                    now=now,
                    reason="Worker re-registered before previous job finished.",
                )
            await db.refresh(existing)
            for gpu in gpus:
                await db.refresh(gpu)
            return _to_worker_response(
                existing,
                gpus,
                now=datetime.now(UTC),
                timeout_seconds=timeout_seconds,
            )

        worker = Worker(
            owner_user_id=current_user.user_id,
            worker_name=worker_name,
            hostname=hostname,
            status="online",
            sharing_enabled=False,
            last_seen=now,
            cuda_version=_clean_optional_text(payload.cuda_version),
            driver_version=_clean_optional_text(payload.driver_version),
            pytorch_version=_clean_optional_text(payload.pytorch_version),
            cuda_runtime_version=_clean_optional_text(payload.cuda_runtime_version),
            listen_port=payload.listen_port,
            advertised_host=payload.advertised_host or "127.0.0.1",
            ddp_interface=payload.ddp_interface,
        )
        db.add(worker)
        try:
            await db.flush()
            gpus = await _sync_registered_gpus(db, worker, payload)
            await db.commit()
            await db.refresh(worker)
            for gpu in gpus:
                await db.refresh(gpu)
            return _to_worker_response(
                worker,
                gpus,
                now=datetime.now(UTC),
                timeout_seconds=timeout_seconds,
            )
        except IntegrityError:
            await db.rollback()
            if attempt == 1:
                raise

    raise WorkerServiceError(
        status_code=409,
        message="Unable to register worker due to a concurrent update.",
        code="WORKER_CONFLICT",
    )


async def record_worker_heartbeat(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    payload: WorkerHeartbeatRequest,
    timeout_seconds: int,
    *,
    storage: StorageService | None = None,
) -> WorkerHeartbeatResponse:
    """Update worker last_seen + GPU telemetry and return authoritative sharing_enabled."""
    worker = await get_owned_worker(db, worker_id, current_user.user_id, for_update=True)
    now = datetime.now(UTC)

    worker.last_seen = now
    worker.status = payload.status
    if "advertised_host" in payload.model_fields_set and payload.advertised_host is not None:
        worker.advertised_host = payload.advertised_host
    if "ddp_interface" in payload.model_fields_set:
        worker.ddp_interface = payload.ddp_interface
    if payload.driver_version is not None:
        worker.driver_version = _clean_optional_text(payload.driver_version)
    if payload.pytorch_version is not None:
        worker.pytorch_version = _clean_optional_text(payload.pytorch_version)
    if payload.cuda_runtime_version is not None:
        worker.cuda_runtime_version = _clean_optional_text(payload.cuda_runtime_version)

    gpus = await _load_worker_gpus(db, worker.worker_id)
    gpus_by_id = {gpu.gpu_id: gpu for gpu in gpus}

    for idx, update_item in enumerate(payload.gpu_devices):
        target_gpu: GpuDevice | None = None
        if update_item.gpu_id is not None:
            target_gpu = gpus_by_id.get(update_item.gpu_id)
        elif idx < len(gpus):
            target_gpu = gpus[idx]

        if target_gpu is None:
            continue

        if update_item.gpu_name and update_item.gpu_name.strip():
            target_gpu.gpu_name = update_item.gpu_name.strip()
        target_gpu.available_vram_mb = update_item.available_vram_mb
        target_gpu.utilization_percent = update_item.utilization_percent
        target_gpu.status = update_item.status
        if update_item.temperature_c is not None:
            target_gpu.temperature_c = update_item.temperature_c
        if update_item.compute_capability is not None:
            target_gpu.compute_capability = _clean_optional_text(update_item.compute_capability)

    async with job_transaction(db, storage) as tx:
        if payload.status == "offline":
            await tx.reconcile_worker_jobs(
                worker,
                now=now,
                reason="Worker disconnected cleanly while job execution was incomplete.",
            )
        cancelling_rows = list(
            (
                await db.scalars(
                    select(JobWorker).where(
                        JobWorker.worker_id == worker.worker_id,
                        JobWorker.status == "cancelling",
                    )
                )
            ).all()
        )
    await db.refresh(worker)
    online = is_worker_online(worker, datetime.now(UTC), timeout_seconds)

    return WorkerHeartbeatResponse(
        worker_id=str(worker.worker_id),
        status="online" if online else "offline",
        sharing_enabled=worker.sharing_enabled,
        last_seen=worker.last_seen or now,
        advertised_host=worker.advertised_host,
        ddp_interface=worker.ddp_interface,
        cancelling_job_worker_ids=[str(row.job_worker_id) for row in cancelling_rows],
        cancelling_job_ids=[str(row.job_id) for row in cancelling_rows],
        gpus=[_to_gpu_response(gpu, worker_online=online) for gpu in gpus],
    )


async def set_worker_sharing(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    sharing_enabled: bool,
    timeout_seconds: int,
    *,
    storage: StorageService | None = None,
) -> WorkerResponse:
    """Persist sharing_enabled toggle and stop active/approved jobs if disabled."""
    worker = await get_owned_worker(db, worker_id, current_user.user_id, for_update=True)
    now = datetime.now(UTC)
    worker.sharing_enabled = sharing_enabled
    async with job_transaction(db, storage) as tx:
        if not sharing_enabled:
            await tx.stop_active_jobs_for_worker(worker, now=now)
    await db.refresh(worker)
    gpus = await _load_worker_gpus(db, worker.worker_id)
    return _to_worker_response(
        worker,
        gpus,
        now=datetime.now(UTC),
        timeout_seconds=timeout_seconds,
    )


async def list_my_workers(
    db: AsyncSession,
    current_user: User,
    timeout_seconds: int,
) -> MyWorkersResponse:
    """Return the caller's workers with computed online/offline status and GPUs."""
    workers = list(
        (
            await db.scalars(
                select(Worker)
                .where(Worker.owner_user_id == current_user.user_id)
                .order_by(Worker.last_seen.desc().nulls_last(), Worker.worker_name.asc())
            )
        ).all()
    )

    gpus_by_worker: dict[UUID, list[GpuDevice]] = {w.worker_id: [] for w in workers}
    if workers:
        all_gpus = (
            await db.scalars(
                select(GpuDevice)
                .where(GpuDevice.worker_id.in_(list(gpus_by_worker.keys())))
                .order_by(GpuDevice.gpu_id.asc())
            )
        ).all()
        for gpu in all_gpus:
            gpus_by_worker[gpu.worker_id].append(gpu)

    now = datetime.now(UTC)
    return MyWorkersResponse(
        workers=[
            _to_worker_response(
                worker,
                gpus_by_worker[worker.worker_id],
                now=now,
                timeout_seconds=timeout_seconds,
            )
            for worker in workers
        ],
        heartbeat_timeout_seconds=timeout_seconds,
    )


async def _accepted_friend_ids(db: AsyncSession, user_id: UUID) -> set[UUID]:
    edges = (
        await db.scalars(
            select(Friendship).where(
                and_(
                    Friendship.status == "accepted",
                    or_(
                        Friendship.requester_id == user_id,
                        Friendship.receiver_id == user_id,
                    ),
                )
            )
        )
    ).all()
    return {
        edge.receiver_id if edge.requester_id == user_id else edge.requester_id
        for edge in edges
    }


async def list_available_peer_gpus(
    db: AsyncSession,
    current_user: User,
    timeout_seconds: int,
) -> AvailablePeerGpusResponse:
    """Return GPUs belonging exclusively to accepted online sharing friends."""
    friend_ids = await _accepted_friend_ids(db, current_user.user_id)
    if not friend_ids:
        return AvailablePeerGpusResponse(gpus=[])

    cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)
    rows = (
        await db.execute(
            select(GpuDevice, Worker, User)
            .join(Worker, GpuDevice.worker_id == Worker.worker_id)
            .join(User, Worker.owner_user_id == User.user_id)
            .where(
                Worker.owner_user_id.in_(friend_ids),
                Worker.owner_user_id != current_user.user_id,
                Worker.sharing_enabled.is_(True),
                Worker.status == "online",
                Worker.last_seen.is_not(None),
                Worker.last_seen >= cutoff,
                GpuDevice.status != "offline",
            )
            .order_by(GpuDevice.available_vram_mb.desc(), GpuDevice.gpu_name.asc())
        )
    ).all()

    return AvailablePeerGpusResponse(
        gpus=[
            AvailablePeerGpuResponse(
                owner_name=owner.name,
                owner_aether_id=owner.aether_id,
                worker_id=str(worker.worker_id),
                worker_name=worker.worker_name,
                gpu_id=str(gpu.gpu_id),
                gpu_name=gpu.gpu_name,
                total_vram_mb=gpu.total_vram_mb,
                available_vram_mb=gpu.available_vram_mb,
                utilization_percent=gpu.utilization_percent,
                status=gpu.status,  # type: ignore[arg-type]
                last_seen=worker.last_seen,  # type: ignore[arg-type]
                advertised_host=worker.advertised_host,
                listen_port=worker.listen_port,
                cuda_version=worker.cuda_version,
                driver_version=worker.driver_version,
                pytorch_version=worker.pytorch_version,
                cuda_runtime_version=worker.cuda_runtime_version,
                compute_capability=gpu.compute_capability,
            )
            for gpu, worker, owner in rows
        ]
    )


async def probe_peer_reachability(
    db: AsyncSession,
    current_user: User,
    worker_id: UUID,
    *,
    timeout_seconds: float = 1.5,
) -> PeerReachabilityResponse:
    """Probe TCP RTT to an authorized friend's (or own) worker advertised host without accepting user IPs."""
    worker = await db.scalar(select(Worker).where(Worker.worker_id == worker_id))
    if worker is None:
        raise WorkerServiceError(
            status_code=404,
            message="Worker not found.",
            code="WORKER_NOT_FOUND",
        )
    if worker.owner_user_id != current_user.user_id:
        friend_ids = await _accepted_friend_ids(db, current_user.user_id)
        if worker.owner_user_id not in friend_ids:
            raise WorkerServiceError(
                status_code=404,
                message="Worker not found.",
                code="WORKER_NOT_FOUND",
            )

    worker_id_str = str(worker.worker_id)
    host = worker.advertised_host
    port = worker.listen_port or 8765
    network_class = classify_peer_network(host)
    await db.rollback()
    if not host:
        return PeerReachabilityResponse(
            worker_id=worker_id_str,
            advertised_host=None,
            listen_port=port,
            network_class=network_class,
            reachable=False,
            latency_ms=None,
            probe_mode="missing_host",
        )

    started = time.perf_counter()
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout_seconds,
        )
        elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
        except (OSError, TimeoutError):
            pass
        del reader
        return PeerReachabilityResponse(
            worker_id=worker_id_str,
            advertised_host=host,
            listen_port=port,
            network_class=network_class,
            reachable=True,
            latency_ms=elapsed_ms,
            probe_mode="tcp_connect",
        )
    except ConnectionRefusedError:
        # Remote TCP stack answered with RST, confirming host reachability while DDP port is idle.
        elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))
        return PeerReachabilityResponse(
            worker_id=worker_id_str,
            advertised_host=host,
            listen_port=port,
            network_class=network_class,
            reachable=True,
            latency_ms=elapsed_ms,
            probe_mode="tcp_rst",
        )
    except (OSError, TimeoutError):
        return PeerReachabilityResponse(
            worker_id=worker_id_str,
            advertised_host=host,
            listen_port=port,
            network_class=network_class,
            reachable=False,
            latency_ms=None,
            probe_mode="unreachable",
        )
