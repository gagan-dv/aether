from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

JobStatus = Literal[
    "pending",
    "pending_approval",
    "approved",
    "running",
    "completed",
    "failed",
    "rejected",
    "stopped",
]
TrainingMode = Literal["single", "distributed"]
DdpBackend = Literal["auto", "nccl", "gloo"]
ApprovalDecision = Literal["pending", "approved", "rejected"]
RespondDecision = Literal["approved", "rejected"]
CompleteJobStatus = Literal["completed", "failed", "stopped"]


class JobCreateRequest(BaseModel):
    """Requester payload to create a single-GPU or multi-worker DDP training job."""

    job_name: str = Field(min_length=1, max_length=160)
    target_worker_id: UUID | None = None
    target_worker_ids: list[UUID] | None = None
    training_mode: TrainingMode = "single"
    ddp_backend: DdpBackend = "auto"
    entry_file: str = Field(min_length=1, max_length=255)
    requirements_file: str | None = Field(default=None, max_length=255)
    configuration: dict[str, Any] = Field(default_factory=dict)
    archive_filename: str = Field(min_length=1, max_length=255)
    archive_sha256: str = Field(min_length=64, max_length=64)
    archive_size_bytes: int = Field(gt=0)
    transfer_base_url: str | None = Field(default=None, max_length=512)
    resume_from_artifact_id: UUID | None = None
    resume_from_job_id: UUID | None = None


class JobRespondRequest(BaseModel):
    """Provider decision on a pending training job or specific owned worker approval."""

    decision: RespondDecision
    approval_id: UUID | None = None
    worker_id: UUID | None = None


class PhaseTimingsPayload(BaseModel):
    """Seconds spent in each execution phase on the worker."""

    t_download: float = Field(ge=0.0)
    t_setup: float = Field(ge=0.0)
    t_train: float = Field(ge=0.0)
    t_upload: float = Field(ge=0.0)


class ArtifactResponse(BaseModel):
    """Serialized job input archive or output artifact with optional presigned download URL."""

    artifact_id: str
    artifact_name: str
    artifact_type: str
    storage_key: str
    file_hash: str
    size_bytes: int
    uploaded_at: datetime
    download_url: str | None = None


class JobApprovalResponse(BaseModel):
    """Serialized approval state attached to a job worker target."""

    approval_id: str
    worker_id: str
    worker_name: str | None = None
    approver_user_id: str
    approver_name: str | None = None
    approver_aether_id: str | None = None
    decision: ApprovalDecision
    decided_at: datetime | None = None


class JobWorkerSummary(BaseModel):
    """Serialized per-rank worker assignment state and rendezvous host metadata."""

    job_worker_id: str
    worker_id: str
    worker_name: str | None = None
    owner_user_id: str | None = None
    owner_name: str | None = None
    worker_rank: int
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    advertised_host: str | None = None


JobWorkerResponse = JobWorkerSummary


class JobListItemResponse(BaseModel):
    """Summary job item displayed in sent/received job lists."""

    job_id: str
    job_name: str
    entry_file: str
    training_mode: TrainingMode
    world_size: int
    ddp_backend: DdpBackend = "auto"
    master_addr: str | None = None
    master_port: int | None = None
    status: JobStatus
    sender_user_id: str
    sender_name: str
    sender_aether_id: str
    approver_user_id: str | None = None
    approver_name: str | None = None
    approver_aether_id: str | None = None
    target_worker_id: str | None = None
    target_worker_name: str | None = None
    target_gpu_name: str | None = None
    approval_decision: ApprovalDecision | None = None
    upload_verified: bool = False
    created_at: datetime
    completed_at: datetime | None = None


class JobDetailResponse(JobListItemResponse):
    """Full job detail including configuration, DDP topology, timings, and artifacts."""

    requirements_file: str | None = None
    configuration: dict[str, Any] = Field(default_factory=dict)
    runtime_metadata: dict[str, Any] = Field(default_factory=dict)
    transfer_base_url: str | None = None
    phase_timings: PhaseTimingsPayload | None = None
    cuda_oom_detected: bool = False
    error_message: str | None = None
    worker_rank: int | None = None
    approval: JobApprovalResponse | None = None
    approvals: list[JobApprovalResponse] = Field(default_factory=list)
    worker_assignment: JobWorkerSummary | None = None
    workers: list[JobWorkerSummary] = Field(default_factory=list)
    artifacts: list[ArtifactResponse] = Field(default_factory=list)


class JobCreateResponse(BaseModel):
    """Response after queuing a pending job with P2P mesh transfer metadata (or legacy upload URL)."""

    job: JobDetailResponse
    upload_url: str | None = None
    storage_key: str
    transfer_base_url: str | None = None
    transfer_token: str | None = None


class JobsListResponse(BaseModel):
    """Sent and received job rosters for the authenticated operator."""

    sent_jobs: list[JobListItemResponse]
    received_jobs: list[JobListItemResponse]


class WorkerJobClaimResponse(BaseModel):
    """Claimed job descriptor, DDP rank context, and P2P mesh transfer metadata."""

    job: JobDetailResponse | None = None
    training_mode: TrainingMode | None = None
    worker_rank: int | None = None
    world_size: int | None = None
    master_addr: str | None = None
    master_port: int | None = None
    ddp_backend: DdpBackend | None = None
    transfer_base_url: str | None = None
    transfer_token: str | None = None
    input_download_url: str | None = None
    input_sha256: str | None = None
    archive_filename: str | None = None
    resume_download_url: str | None = None
    resume_sha256: str | None = None
    resume_filename: str | None = None


class JobEventInput(BaseModel):
    """Single log/lifecycle event submitted by an executing worker."""

    event_type: str = Field(min_length=1, max_length=64)
    message: str = Field(max_length=8000)


class JobEventsBatchRequest(BaseModel):
    """Batch of events pushed by a worker during execution."""

    worker_id: UUID | None = None
    events: list[JobEventInput] = Field(min_length=1, max_length=500)


class JobEventsBatchResponse(BaseModel):
    """Event ingestion confirmation carrying immediate remote stop signal."""

    accepted_count: int
    should_stop: bool


class ArtifactPresignRequest(BaseModel):
    """Request to presign an output artifact upload path in RustFS."""

    worker_id: UUID | None = None
    artifact_name: str = Field(min_length=1, max_length=255)
    content_type: str | None = Field(default=None, max_length=128)


class ArtifactPresignResponse(BaseModel):
    """Presigned PUT target returned to an executing worker."""

    upload_url: str
    storage_key: str


class CompletedArtifactInput(BaseModel):
    """Uploaded output artifact metadata recorded upon job completion."""

    artifact_name: str = Field(min_length=1, max_length=255)
    artifact_type: str = Field(default="output_artifact", min_length=1, max_length=64)
    storage_key: str | None = Field(default=None, max_length=512)
    file_hash: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(ge=0)


class JobCompleteRequest(BaseModel):
    """Final execution summary reported by an assigned worker."""

    worker_id: UUID | None = None
    status: CompleteJobStatus
    phase_timings: PhaseTimingsPayload
    cuda_oom_detected: bool = False
    error_message: str | None = Field(default=None, max_length=2000)
    artifacts: list[CompletedArtifactInput] = Field(default_factory=list)


class JobEventItemResponse(BaseModel):
    """Serialized chronological job event."""

    event_id: str
    seq: int
    worker_id: str | None = None
    worker_rank: int | None = None
    event_type: str
    message: str
    created_at: datetime


class JobEventsFeedResponse(BaseModel):
    """Cursor-paginated log/event feed for UI polling or WS catch-up."""

    job_id: str
    job_status: JobStatus
    events: list[JobEventItemResponse]
    has_more: bool
    next_after_event_id: str | None = None


class ArchiveFileEntry(BaseModel):
    """Archive member metadata entry displayed in pre-approval code inspection."""

    path: str
    size_bytes: int
    is_text: bool
    is_entry_file: bool


class JobArchivePreviewResponse(BaseModel):
    """Pre-approval archive file listing, bounded text previews, and static AST safety findings."""

    job_id: str
    archive_filename: str
    total_files: int
    files: list[ArchiveFileEntry]
    previews: dict[str, str]
    truncated_files: list[str] = Field(default_factory=list)
    safety_warnings: list[str]
