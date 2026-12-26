"""Backward-compatible facade exposing job read, hydration, and event-paging APIs."""

from app.services.job_lifecycle import (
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

__all__ = [
    "HydratedJobContext",
    "JobEventsPage",
    "authorize_job_participant",
    "get_job_detail",
    "hydrate_jobs_map",
    "list_job_events_feed",
    "list_jobs_for_user",
    "load_job_detail",
    "load_job_events_page",
    "to_job_detail_response",
    "to_job_list_item",
]
