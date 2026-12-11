"""add worker identity constraint, GPU metric checks, and telemetry metadata

Revision ID: 0003_worker_gpu_constraints
Revises: 0002_friendships_constraints
Create Date: 2026-12-11 13:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0003_worker_gpu_constraints"
down_revision: Union[str, Sequence[str], None] = "0002_friendships_constraints"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add worker identity uniqueness, optional telemetry metadata, and check constraints."""
    op.add_column("workers", sa.Column("cuda_version", sa.String(length=64), nullable=True))
    op.add_column("workers", sa.Column("listen_port", sa.Integer(), nullable=True))
    op.create_unique_constraint(
        op.f("uq_workers_owner_worker_hostname"),
        "workers",
        ["owner_user_id", "worker_name", "hostname"],
    )
    op.create_check_constraint(
        op.f("ck_workers_valid_worker_status"),
        "workers",
        "status IN ('online', 'offline')",
    )

    op.add_column("gpu_devices", sa.Column("temperature_c", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_gpu_devices_valid_gpu_metrics"),
        "gpu_devices",
        "total_vram_mb >= 0 AND available_vram_mb >= 0 "
        "AND utilization_percent >= 0 AND utilization_percent <= 100",
    )
    op.create_check_constraint(
        op.f("ck_gpu_devices_valid_gpu_status"),
        "gpu_devices",
        "status IN ('available', 'busy', 'offline')",
    )


def downgrade() -> None:
    """Revert worker and GPU device schema additions."""
    op.drop_constraint(
        op.f("ck_gpu_devices_valid_gpu_status"),
        "gpu_devices",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_gpu_devices_valid_gpu_metrics"),
        "gpu_devices",
        type_="check",
    )
    op.drop_column("gpu_devices", "temperature_c")

    op.drop_constraint(
        op.f("ck_workers_valid_worker_status"),
        "workers",
        type_="check",
    )
    op.drop_constraint(
        op.f("uq_workers_owner_worker_hostname"),
        "workers",
        type_="unique",
    )
    op.drop_column("workers", "listen_port")
    op.drop_column("workers", "cuda_version")
