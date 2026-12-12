from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Job(Base):
    """Submitted ML training run scheduled across one or more peer workers."""

    __tablename__ = "jobs"

    job_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    sender_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    job_name: Mapped[str] = mapped_column(String(160), nullable=False)
    entry_file: Mapped[str] = mapped_column(String(255), nullable=False)
    requirements_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dataset_reference: Mapped[str | None] = mapped_column(String(512), nullable=True)
    configuration: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    runtime_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    training_mode: Mapped[str] = mapped_column(
        SAEnum(
            "single",
            "distributed",
            name="training_mode",
            native_enum=False,
            length=32,
        ),
        nullable=False,
    )
    world_size: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
    status: Mapped[str] = mapped_column(
        SAEnum(
            "pending",
            "pending_approval",
            "approved",
            "running",
            "completed",
            "failed",
            "rejected",
            "stopped",
            name="job_status",
            native_enum=False,
            length=32,
        ),
        nullable=False,
        server_default="pending",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        Index("ix_jobs_status_created_at", "status", "created_at"),
    )
