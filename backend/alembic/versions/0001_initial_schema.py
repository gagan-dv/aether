"""initial aether schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-11 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create initial Aether tables."""
    op.create_table(
        "users",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("aether_id", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_users")),
    )
    op.create_index(op.f("ix_users_aether_id"), "users", ["aether_id"], unique=True)
    op.create_index(op.f("ix_users_email"), "users", ["email"], unique=True)

    op.create_table(
        "revoked_tokens",
        sa.Column("jti", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("jti", name=op.f("pk_revoked_tokens")),
    )
    op.create_index(
        op.f("ix_revoked_tokens_expires_at"),
        "revoked_tokens",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "friendships",
        sa.Column("friendship_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requester_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("receiver_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "accepted",
                "rejected",
                name="friendship_status",
                native_enum=False,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "requester_id <> receiver_id",
            name=op.f("ck_friendships_no_self_friendship"),
        ),
        sa.ForeignKeyConstraint(
            ["receiver_id"],
            ["users.user_id"],
            name=op.f("fk_friendships_receiver_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requester_id"],
            ["users.user_id"],
            name=op.f("fk_friendships_requester_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("friendship_id", name=op.f("pk_friendships")),
        sa.UniqueConstraint(
            "requester_id",
            "receiver_id",
            name=op.f("uq_friendships_requester_receiver"),
        ),
    )
    op.create_index(
        op.f("ix_friendships_receiver_id"),
        "friendships",
        ["receiver_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_friendships_requester_id"),
        "friendships",
        ["requester_id"],
        unique=False,
    )

    op.create_table(
        "workers",
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_name", sa.String(length=120), nullable=False),
        sa.Column("hostname", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "online",
                "offline",
                name="worker_status",
                native_enum=False,
                length=32,
            ),
            server_default="offline",
            nullable=False,
        ),
        sa.Column(
            "sharing_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.user_id"],
            name=op.f("fk_workers_owner_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("worker_id", name=op.f("pk_workers")),
    )
    op.create_index(
        op.f("ix_workers_owner_user_id"),
        "workers",
        ["owner_user_id"],
        unique=False,
    )

    op.create_table(
        "jobs",
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_name", sa.String(length=160), nullable=False),
        sa.Column("entry_file", sa.String(length=255), nullable=False),
        sa.Column("requirements_file", sa.String(length=255), nullable=True),
        sa.Column("dataset_reference", sa.String(length=512), nullable=True),
        sa.Column(
            "configuration",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "training_mode",
            sa.Enum(
                "single",
                "distributed",
                name="training_mode",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "world_size",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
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
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["sender_user_id"],
            ["users.user_id"],
            name=op.f("fk_jobs_sender_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_id", name=op.f("pk_jobs")),
    )
    op.create_index(
        op.f("ix_jobs_sender_user_id"),
        "jobs",
        ["sender_user_id"],
        unique=False,
    )

    op.create_table(
        "gpu_devices",
        sa.Column("gpu_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("gpu_name", sa.String(length=160), nullable=False),
        sa.Column("total_vram_mb", sa.Integer(), nullable=False),
        sa.Column("available_vram_mb", sa.Integer(), nullable=False),
        sa.Column("utilization_percent", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "available",
                "busy",
                "offline",
                name="gpu_device_status",
                native_enum=False,
                length=32,
            ),
            server_default="offline",
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.worker_id"],
            name=op.f("fk_gpu_devices_worker_id_workers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("gpu_id", name=op.f("pk_gpu_devices")),
    )
    op.create_index(
        op.f("ix_gpu_devices_worker_id"),
        "gpu_devices",
        ["worker_id"],
        unique=False,
    )

    op.create_table(
        "job_approvals",
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approver_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "decision",
            sa.Enum(
                "pending",
                "approved",
                "rejected",
                name="approval_decision",
                native_enum=False,
                length=32,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["approver_user_id"],
            ["users.user_id"],
            name=op.f("fk_job_approvals_approver_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.job_id"],
            name=op.f("fk_job_approvals_job_id_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.worker_id"],
            name=op.f("fk_job_approvals_worker_id_workers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("approval_id", name=op.f("pk_job_approvals")),
    )
    op.create_index(
        op.f("ix_job_approvals_approver_user_id"),
        "job_approvals",
        ["approver_user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_job_approvals_job_id"),
        "job_approvals",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_job_approvals_worker_id"),
        "job_approvals",
        ["worker_id"],
        unique=False,
    )

    op.create_table(
        "job_workers",
        sa.Column("job_worker_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_rank", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="assigned",
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.job_id"],
            name=op.f("fk_job_workers_job_id_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.worker_id"],
            name=op.f("fk_job_workers_worker_id_workers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_worker_id", name=op.f("pk_job_workers")),
    )
    op.create_index(
        op.f("ix_job_workers_job_id"),
        "job_workers",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_job_workers_worker_id"),
        "job_workers",
        ["worker_id"],
        unique=False,
    )

    op.create_table(
        "job_events",
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.job_id"],
            name=op.f("fk_job_events_job_id_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.worker_id"],
            name=op.f("fk_job_events_worker_id_workers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_job_events")),
    )
    op.create_index(
        op.f("ix_job_events_job_id"),
        "job_events",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_job_events_worker_id"),
        "job_events",
        ["worker_id"],
        unique=False,
    )

    op.create_table(
        "artifacts",
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("artifact_name", sa.String(length=255), nullable=False),
        sa.Column("artifact_type", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("file_hash", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.job_id"],
            name=op.f("fk_artifacts_job_id_jobs"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["workers.worker_id"],
            name=op.f("fk_artifacts_worker_id_workers"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("artifact_id", name=op.f("pk_artifacts")),
    )
    op.create_index(
        op.f("ix_artifacts_job_id"),
        "artifacts",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_artifacts_worker_id"),
        "artifacts",
        ["worker_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop initial Aether tables in reverse dependency order."""
    op.drop_index(op.f("ix_artifacts_worker_id"), table_name="artifacts")
    op.drop_index(op.f("ix_artifacts_job_id"), table_name="artifacts")
    op.drop_table("artifacts")

    op.drop_index(op.f("ix_job_events_worker_id"), table_name="job_events")
    op.drop_index(op.f("ix_job_events_job_id"), table_name="job_events")
    op.drop_table("job_events")

    op.drop_index(op.f("ix_job_workers_worker_id"), table_name="job_workers")
    op.drop_index(op.f("ix_job_workers_job_id"), table_name="job_workers")
    op.drop_table("job_workers")

    op.drop_index(op.f("ix_job_approvals_worker_id"), table_name="job_approvals")
    op.drop_index(op.f("ix_job_approvals_job_id"), table_name="job_approvals")
    op.drop_index(op.f("ix_job_approvals_approver_user_id"), table_name="job_approvals")
    op.drop_table("job_approvals")

    op.drop_index(op.f("ix_gpu_devices_worker_id"), table_name="gpu_devices")
    op.drop_table("gpu_devices")

    op.drop_index(op.f("ix_jobs_sender_user_id"), table_name="jobs")
    op.drop_table("jobs")

    op.drop_index(op.f("ix_workers_owner_user_id"), table_name="workers")
    op.drop_table("workers")

    op.drop_index(op.f("ix_friendships_requester_id"), table_name="friendships")
    op.drop_index(op.f("ix_friendships_receiver_id"), table_name="friendships")
    op.drop_table("friendships")

    op.drop_index(op.f("ix_revoked_tokens_expires_at"), table_name="revoked_tokens")
    op.drop_table("revoked_tokens")

    op.drop_index(op.f("ix_users_email"), table_name="users")
    op.drop_index(op.f("ix_users_aether_id"), table_name="users")
    op.drop_table("users")
