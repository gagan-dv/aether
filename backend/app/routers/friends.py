from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import TokenClaims
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.friends import (
    FriendActionResponse,
    FriendRequestCreate,
    FriendRequestRespond,
    FriendsListResponse,
    FriendSearchResponse,
)
from app.services.friend_service import (
    list_friends,
    remove_friend_or_cancel_request,
    respond_to_friend_request,
    search_peer_by_aether_id,
    send_friend_request,
)

from app.services.storage_service import StorageService, get_storage_service

router = APIRouter(prefix="/api/v1/friends", tags=["friends"])


@router.get("/search", response_model=FriendSearchResponse)
async def search_peer(
    aether_id: str = Query(min_length=1, max_length=64),
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> FriendSearchResponse:
    """Exact-match peer lookup by Aether ID (returns 404 for unknown or self)."""
    user, _claims = auth
    return await search_peer_by_aether_id(db, user, aether_id)


@router.post(
    "/requests",
    response_model=FriendActionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_friend_request(
    payload: FriendRequestCreate,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> FriendActionResponse:
    """Send a pending friend request using an exact Aether ID or receiver user ID."""
    user, _claims = auth
    return await send_friend_request(db, user, payload)


@router.get("", response_model=FriendsListResponse)
async def get_friends(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> FriendsListResponse:
    """Return bidirectional accepted friends and incoming/outgoing pending requests."""
    user, _claims = auth
    return await list_friends(db, user)


@router.post(
    "/requests/{friendship_id}/respond",
    response_model=FriendActionResponse,
)
async def respond_to_request(
    friendship_id: UUID,
    payload: FriendRequestRespond,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> FriendActionResponse:
    """Accept or reject an incoming pending friend request atomically."""
    user, _claims = auth
    return await respond_to_friend_request(
        db,
        user,
        friendship_id,
        payload.decision,
    )


@router.delete("/{friendship_id}")
async def delete_friendship(
    friendship_id: UUID,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> dict[str, str]:
    """Unfriend an accepted peer or cancel an outgoing pending request."""
    user, _claims = auth
    detail = await remove_friend_or_cancel_request(db, user, friendship_id, storage=storage)
    return {"detail": detail}
