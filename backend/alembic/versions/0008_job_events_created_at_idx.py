"""add composite index on job_events(job_id, created_at)

Revision ID: 0008_job_events_created_at_idx
Revises: 0007_gpu_hardware_runtime
Create Date: 2026-12-18 07:08:00.000000

Note: jobs(status, created_at) (`ix_jobs_status_created_at`) and
job_workers(worker_id, status) (`ix_job_workers_worker_status`) already exist
in earlier migrations.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0008_job_events_created_at_idx"
down_revision: Union[str, Sequence[str], None] = "0007_gpu_hardware_runtime"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add composite index for chronological job event queries."""
    op.create_index(
        op.f("ix_job_events_job_id_created_at"),
        "job_events",
        ["job_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop composite index on job_events(job_id, created_at)."""
    op.drop_index(op.f("ix_job_events_job_id_created_at"), table_name="job_events")
