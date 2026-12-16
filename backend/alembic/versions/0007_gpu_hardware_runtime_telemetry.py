"""add GPU compute capability and worker driver/runtime telemetry columns

Revision ID: 0007_gpu_hardware_runtime
Revises: 0006_ddp_and_worker_networking
Create Date: 2026-12-16 10:58:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_gpu_hardware_runtime"
down_revision: Union[str, Sequence[str], None] = "0006_ddp_and_worker_networking"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable runtime/hardware telemetry columns to workers and gpu_devices."""
    op.add_column("workers", sa.Column("driver_version", sa.String(length=64), nullable=True))
    op.add_column("workers", sa.Column("pytorch_version", sa.String(length=64), nullable=True))
    op.add_column("workers", sa.Column("cuda_runtime_version", sa.String(length=64), nullable=True))
    op.add_column("gpu_devices", sa.Column("compute_capability", sa.String(length=32), nullable=True))


def downgrade() -> None:
    """Remove nullable runtime/hardware telemetry columns."""
    op.drop_column("gpu_devices", "compute_capability")
    op.drop_column("workers", "cuda_runtime_version")
    op.drop_column("workers", "pytorch_version")
    op.drop_column("workers", "driver_version")
