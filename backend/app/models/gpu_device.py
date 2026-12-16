from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Enum as SAEnum, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class GpuDevice(Base):
    """GPU hardware device attached to a registered worker."""

    __tablename__ = "gpu_devices"

    gpu_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    worker_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workers.worker_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    gpu_name: Mapped[str] = mapped_column(String(160), nullable=False)
    total_vram_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    available_vram_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    utilization_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    temperature_c: Mapped[int | None] = mapped_column(Integer, nullable=True)
    compute_capability: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(
        SAEnum(
            "available",
            "busy",
            "offline",
            name="gpu_device_status",
            native_enum=False,
            length=32,
        ),
        nullable=False,
        server_default="offline",
    )

    __table_args__ = (
        CheckConstraint(
            "total_vram_mb >= 0 AND available_vram_mb >= 0 "
            "AND utilization_percent >= 0 AND utilization_percent <= 100",
            name="valid_gpu_metrics",
        ),
        CheckConstraint(
            "status IN ('available', 'busy', 'offline')",
            name="valid_gpu_status",
        ),
    )
