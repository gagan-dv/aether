"""add worker networking reachability metadata and job_worker rank/status indexes

Revision ID: 0006_ddp_and_worker_networking
Revises: 0005_job_reliability
Create Date: 2026-12-12 16:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0006_ddp_and_worker_networking"
down_revision: Union[str, Sequence[str], None] = "0005_job_reliability"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add worker advertised_host/ddp_interface and job_worker rank uniqueness + status index."""
    op.add_column(
        "workers",
        sa.Column("advertised_host", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "workers",
        sa.Column("ddp_interface", sa.String(length=64), nullable=True),
    )
    op.create_unique_constraint(
        "uq_job_workers_job_worker_rank_pair",
        "job_workers",
        ["job_id", "worker_rank"],
    )
    op.create_index(
        "ix_job_workers_worker_status",
        "job_workers",
        ["worker_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    """Revert Phase 4A worker networking columns and job_worker rank/status index."""
    op.drop_index("ix_job_workers_worker_status", table_name="job_workers")
    op.drop_constraint(
        "uq_job_workers_job_worker_rank_pair",
        "job_workers",
        type_="unique",
    )
    op.drop_column("workers", "ddp_interface")
    op.drop_column("workers", "advertised_host")
