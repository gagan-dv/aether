"""add symmetric pair unique index and status check constraint on friendships

Revision ID: 0002_friendships_constraints
Revises: 0001_initial_schema
Create Date: 2026-12-11 12:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0002_friendships_constraints"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add symmetric pair unique index and explicit friendship status constraint."""
    op.create_check_constraint(
        op.f("ck_friendships_valid_friendship_status"),
        "friendships",
        "status IN ('pending', 'accepted', 'rejected')",
    )
    op.create_index(
        "uq_friendships_symmetric_pair",
        "friendships",
        [
            sa.text("LEAST(requester_id, receiver_id)"),
            sa.text("GREATEST(requester_id, receiver_id)"),
        ],
        unique=True,
    )


def downgrade() -> None:
    """Drop symmetric pair unique index and explicit friendship status constraint."""
    op.drop_index("uq_friendships_symmetric_pair", table_name="friendships")
    op.drop_constraint(
        op.f("ck_friendships_valid_friendship_status"),
        "friendships",
        type_="check",
    )
