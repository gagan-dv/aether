from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Worker(Base):
    """Local workstation worker node owned by an Aether user."""

    __tablename__ = "workers"

    worker_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    owner_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    worker_name: Mapped[str] = mapped_column(String(120), nullable=False)
    hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        SAEnum(
            "online",
            "offline",
            name="worker_status",
            native_enum=False,
            length=32,
        ),
        nullable=False,
        server_default="offline",
    )
    sharing_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cuda_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    driver_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pytorch_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cuda_runtime_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    listen_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    advertised_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ddp_interface: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "owner_user_id",
            "worker_name",
            "hostname",
            name="owner_worker_hostname",
        ),
        CheckConstraint(
            "status IN ('online', 'offline')",
            name="valid_worker_status",
        ),
    )
