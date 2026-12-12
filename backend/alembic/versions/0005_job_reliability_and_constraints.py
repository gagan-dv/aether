"""add artifact key uniqueness, job sweeper index, and job_worker status constraint

Revision ID: 0005_job_reliability_and_constraints
Revises: 0004_job_orchestration_indexes
Create Date: 2026-12-12 13:35:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005_job_reliability"
down_revision: Union[str, Sequence[str], None] = "0004_job_orchestration_indexes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add deduplicated artifact storage keys, job status index, and job_worker status check."""
    op.create_unique_constraint(
        op.f("uq_artifacts_artifacts_job_storage_key"),
        "artifacts",
        ["job_id", "storage_key"],
    )
    op.create_index(
        "ix_jobs_status_created_at",
        "jobs",
        ["status", "created_at"],
        unique=False,
    )
    op.create_check_constraint(
        "ck_job_workers_job_worker_status_valid",
        "job_workers",
        "status IN ('pending', 'assigned', 'running', 'cancelling', 'completed', 'failed', 'rejected', 'stopped')",
    )


def downgrade() -> None:
    """Drop Phase 3B audit reliability constraints and index."""
    op.drop_constraint(
        "ck_job_workers_job_worker_status_valid",
        "job_workers",
        type_="check",
    )
    op.drop_index("ix_jobs_status_created_at", table_name="jobs")
    op.drop_constraint(
        op.f("uq_artifacts_artifacts_job_storage_key"),
        "artifacts",
        type_="unique",
    )
