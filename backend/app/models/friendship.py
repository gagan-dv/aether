from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Friendship(Base):
    """Mutual trust edge between two Aether users."""

    __tablename__ = "friendships"

    friendship_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    requester_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    receiver_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        SAEnum(
            "pending",
            "accepted",
            "rejected",
            name="friendship_status",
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

    __table_args__ = (
        UniqueConstraint(
            "requester_id",
            "receiver_id",
            name="requester_receiver",
        ),
        CheckConstraint(
            "requester_id <> receiver_id",
            name="no_self_friendship",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected')",
            name="valid_friendship_status",
        ),
        Index(
            "uq_friendships_symmetric_pair",
            func.least(requester_id, receiver_id),
            func.greatest(requester_id, receiver_id),
            unique=True,
        ),
    )
