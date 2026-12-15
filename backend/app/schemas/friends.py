from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

FriendRelationshipStatus = Literal[
    "none",
    "pending_outgoing",
    "pending_incoming",
    "accepted",
]

FriendRequestDecision = Literal["accepted", "rejected"]

FriendshipRowStatus = Literal["pending", "accepted", "rejected"]


class FriendSearchResponse(BaseModel):
    """Exact-match peer lookup result and relationship state."""

    user_id: str
    name: str
    aether_id: str
    relationship_status: FriendRelationshipStatus
    friendship_id: str | None = None


class FriendRequestCreate(BaseModel):
    """Payload to send a friend request by exact Aether ID or receiver user ID."""

    aether_id: str | None = Field(default=None, min_length=1, max_length=64)
    receiver_id: UUID | None = None

    @model_validator(mode="after")
    def validate_target_identifier(self) -> "FriendRequestCreate":
        has_aether_id = self.aether_id is not None and bool(self.aether_id.strip())
        if not has_aether_id and self.receiver_id is None:
            raise ValueError("Provide either aether_id or receiver_id.")
        return self


class FriendRequestRespond(BaseModel):
    """Decision payload for an incoming pending friend request."""

    decision: FriendRequestDecision


class FriendSummaryResponse(BaseModel):
    """Serialized peer friendship or pending request item with live activity status."""

    user_id: str
    name: str
    aether_id: str
    friendship_id: str
    created_at: datetime
    active_jobs_count: int = 0
    has_active_job: bool = False


FriendItemResponse = FriendSummaryResponse


class FriendActionResponse(BaseModel):
    """Serialized friendship transition response after request creation or response."""

    friendship_id: str
    user_id: str
    name: str
    aether_id: str
    status: FriendshipRowStatus
    created_at: datetime


class FriendsListResponse(BaseModel):
    """Bidirectional friends roster and pending incoming/outgoing request lists."""

    friends: list[FriendSummaryResponse]
    incoming_requests: list[FriendSummaryResponse]
    outgoing_requests: list[FriendSummaryResponse]
