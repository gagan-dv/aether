"""Public facade for the Aether job lifecycle module."""

from app.services.job_lifecycle._hydration import (
    HydratedJobContext,
    JobEventsPage,
    authorize_job_participant,
    get_job_detail,
    hydrate_jobs_map,
    list_job_events_feed,
    list_jobs_for_user,
    load_job_detail,
    load_job_events_page,
    to_job_detail_response,
    to_job_list_item,
)
from app.services.job_lifecycle._locks import (
    accepted_friend_ids,
    find_friendship_between,
    get_owned_worker,
)
from app.services.job_lifecycle._metadata import get_job_ddp_context, read_metadata
from app.services.job_lifecycle._storage_keys import ARTIFACT_TYPE_INPUT
from app.services.job_lifecycle._sweeper import sweep_stale_jobs_and_workers
from app.services.job_lifecycle._transitions import (
    create_job,
    job_transaction,
    respond_to_job_approval,
    stop_job,
    verify_job_input_upload,
)
from app.services.job_lifecycle._validation import (
    ACTIVE_JOB_STATUSES,
    TERMINAL_JOB_STATUSES,
    JobServiceError,
    is_worker_online,
)
from app.services.job_lifecycle._worker_ops import (
    append_worker_events,
    claim_next_worker_job,
    complete_worker_job,
    presign_job_output_artifact,
)

__all__ = [
    "ACTIVE_JOB_STATUSES",
    "ARTIFACT_TYPE_INPUT",
    "TERMINAL_JOB_STATUSES",
    "HydratedJobContext",
    "JobEventsPage",
    "JobServiceError",
    "accepted_friend_ids",
    "append_worker_events",
    "authorize_job_participant",
    "claim_next_worker_job",
    "complete_worker_job",
    "create_job",
    "find_friendship_between",
    "get_job_ddp_context",
    "get_job_detail",
    "get_owned_worker",
    "hydrate_jobs_map",
    "is_worker_online",
    "job_transaction",
    "list_job_events_feed",
    "list_jobs_for_user",
    "load_job_detail",
    "load_job_events_page",
    "presign_job_output_artifact",
    "read_metadata",
    "respond_to_job_approval",
    "stop_job",
    "sweep_stale_jobs_and_workers",
    "to_job_detail_response",
    "to_job_list_item",
    "verify_job_input_upload",
]
