"""add job_events monotonic seq, job runtime metadata, and assignment uniqueness

Revision ID: 0004_job_orchestration_indexes
Revises: 0003_worker_gpu_constraints
Create Date: 2026-12-12 13:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_job_orchestration_indexes"
down_revision: Union[str, Sequence[str], None] = "0003_worker_gpu_constraints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add runtime metadata column, strict job_event seq cursoring, and assignment uniqueness."""
    op.add_column(
        "jobs",
        sa.Column(
            "runtime_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "job_events",
        sa.Column(
            "seq",
            sa.BigInteger(),
            sa.Identity(always=False),
            nullable=False,
        ),
    )
    op.create_unique_constraint(
        op.f("uq_job_events_seq"),
        "job_events",
        ["seq"],
    )
    op.create_index(
        op.f("ix_job_events_job_id_seq"),
        "job_events",
        ["job_id", "seq"],
        unique=False,
    )
    op.create_unique_constraint(
        op.f("uq_job_approvals_approval_job_worker"),
        "job_approvals",
        ["job_id", "worker_id"],
    )
    op.create_unique_constraint(
        op.f("uq_job_workers_job_worker_pair"),
        "job_workers",
        ["job_id", "worker_id"],
    )


def downgrade() -> None:
    """Remove Phase 3A runtime metadata, job_events seq column, and uniqueness constraints."""
    op.drop_constraint(op.f("uq_job_workers_job_worker_pair"), "job_workers", type_="unique")
    op.drop_constraint(op.f("uq_job_approvals_approval_job_worker"), "job_approvals", type_="unique")
    op.drop_index(op.f("ix_job_events_job_id_seq"), table_name="job_events")
    op.drop_constraint(op.f("uq_job_events_seq"), "job_events", type_="unique")
    op.drop_column("job_events", "seq")
    op.drop_column("jobs", "runtime_metadata")
