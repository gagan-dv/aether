from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class JobWorker(Base):
    """Per-worker rank assignment and execution lifecycle for a training job."""

    __tablename__ = "job_workers"

    job_worker_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    job_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.job_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    worker_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("workers.worker_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    worker_rank: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="assigned",
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint("job_id", "worker_id", name="job_worker_pair"),
        UniqueConstraint(
            "job_id",
            "worker_rank",
            name="uq_job_workers_job_worker_rank_pair",
        ),
        Index("ix_job_workers_worker_status", "worker_id", "status"),
        CheckConstraint(
            "status IN ('pending', 'assigned', 'running', 'cancelling', 'completed', 'failed', 'rejected', 'stopped')",
            name="job_worker_status_valid",
        ),
    )
