import re
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
from app.models.friendship import Friendship
from app.models.job import Job
from app.models.job_approval import JobApproval
from app.models.job_worker import JobWorker
from app.models.user import User
from app.models.worker import Worker
from app.schemas.friends import (
    FriendActionResponse,
    FriendRelationshipStatus,
    FriendRequestCreate,
    FriendRequestDecision,
    FriendsListResponse,
    FriendSearchResponse,
    FriendSummaryResponse,
)

AETHER_ID_PATTERN = re.compile(r"^AETH-[A-Z0-9]{4}-[A-Z0-9]{4}$")


class FriendServiceError(AppServiceError):
    """Domain error raised during peer discovery and friendship lifecycle flows."""


def normalize_aether_id(raw_aether_id: str) -> str:
    """Trim surrounding whitespace and uppercase an Aether ID."""
    return raw_aether_id.strip().upper()


async def _find_friendship_between(
    db: AsyncSession,
    user_a_id: UUID,
    user_b_id: UUID,
    *,
    for_update: bool = False,
) -> Friendship | None:
    stmt = select(Friendship).where(
        or_(
            and_(
                Friendship.requester_id == user_a_id,
                Friendship.receiver_id == user_b_id,
            ),
            and_(
                Friendship.requester_id == user_b_id,
                Friendship.receiver_id == user_a_id,
            ),
        )
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


def _map_relationship_status(
    current_user_id: UUID,
    friendship: Friendship | None,
) -> tuple[FriendRelationshipStatus, str | None]:
    if friendship is None or friendship.status == "rejected":
        return "none", None
    if friendship.status == "accepted":
        return "accepted", str(friendship.friendship_id)
    if friendship.requester_id == current_user_id:
        return "pending_outgoing", str(friendship.friendship_id)
    return "pending_incoming", str(friendship.friendship_id)


def _to_friend_summary(friendship: Friendship, peer: User) -> FriendSummaryResponse:
    return FriendSummaryResponse(
        user_id=str(peer.user_id),
        name=peer.name,
        aether_id=peer.aether_id,
        friendship_id=str(friendship.friendship_id),
        created_at=friendship.created_at,
    )


def _to_friend_action(friendship: Friendship, peer: User) -> FriendActionResponse:
    return FriendActionResponse(
        friendship_id=str(friendship.friendship_id),
        user_id=str(peer.user_id),
        name=peer.name,
        aether_id=peer.aether_id,
        status=friendship.status,  # type: ignore[arg-type]
        created_at=friendship.created_at,
    )


async def search_peer_by_aether_id(
    db: AsyncSession,
    current_user: User,
    raw_aether_id: str,
) -> FriendSearchResponse:
    """Perform an exact-match Aether ID lookup without leaking self or partial matches."""
    cleaned = normalize_aether_id(raw_aether_id)
    if (
        not AETHER_ID_PATTERN.fullmatch(cleaned)
        or cleaned == current_user.aether_id
    ):
        raise FriendServiceError(
            status_code=404,
            message="No peer found with that Aether ID.",
            code="PEER_NOT_FOUND",
            field="aether_id",
        )

    target = await db.scalar(select(User).where(User.aether_id == cleaned))
    if target is None:
        raise FriendServiceError(
            status_code=404,
            message="No peer found with that Aether ID.",
            code="PEER_NOT_FOUND",
            field="aether_id",
        )

    friendship = await _find_friendship_between(
        db,
        current_user.user_id,
        target.user_id,
    )
    rel_status, friendship_id = _map_relationship_status(
        current_user.user_id,
        friendship,
    )
    return FriendSearchResponse(
        user_id=str(target.user_id),
        name=target.name,
        aether_id=target.aether_id,
        relationship_status=rel_status,
        friendship_id=friendship_id,
    )


async def _resolve_request_target(
    db: AsyncSession,
    current_user: User,
    payload: FriendRequestCreate,
) -> User:
    cleaned_aether_id: str | None = None
    if payload.aether_id is not None:
        cleaned_aether_id = normalize_aether_id(payload.aether_id)
        if not AETHER_ID_PATTERN.fullmatch(cleaned_aether_id):
            raise FriendServiceError(
                status_code=422,
                message="Enter an exact Aether ID (format: AETH-XXXX-XXXX).",
                code="INVALID_AETHER_ID",
                field="aether_id",
            )
        if cleaned_aether_id == current_user.aether_id:
            raise FriendServiceError(
                status_code=400,
                message="You cannot send a friend request to yourself.",
                code="SELF_REQUEST",
                field="aether_id",
            )

    if payload.receiver_id is not None and payload.receiver_id == current_user.user_id:
        raise FriendServiceError(
            status_code=400,
            message="You cannot send a friend request to yourself.",
            code="SELF_REQUEST",
            field="receiver_id",
        )

    if payload.receiver_id is not None:
        target = await db.scalar(
            select(User).where(User.user_id == payload.receiver_id)
        )
        if target is None:
            raise FriendServiceError(
                status_code=404,
                message="Target peer was not found.",
                code="PEER_NOT_FOUND",
                field="receiver_id",
            )
        if cleaned_aether_id is not None and target.aether_id != cleaned_aether_id:
            raise FriendServiceError(
                status_code=422,
                message="aether_id and receiver_id do not refer to the same peer.",
                code="IDENTIFIER_MISMATCH",
            )
        return target

    assert cleaned_aether_id is not None
    target = await db.scalar(select(User).where(User.aether_id == cleaned_aether_id))
    if target is None:
        raise FriendServiceError(
            status_code=404,
            message="Target peer was not found.",
            code="PEER_NOT_FOUND",
            field="aether_id",
        )
    return target


async def send_friend_request(
    db: AsyncSession,
    current_user: User,
    payload: FriendRequestCreate,
) -> FriendActionResponse:
    """Create or re-open a pending friend request between the caller and target."""
    target = await _resolve_request_target(db, current_user, payload)

    existing = await _find_friendship_between(
        db,
        current_user.user_id,
        target.user_id,
        for_update=True,
    )
    if existing is not None:
        if existing.status == "accepted":
            raise FriendServiceError(
                status_code=409,
                message="You are already friends with this peer.",
                code="ALREADY_FRIENDS",
            )
        if existing.status == "pending":
            if existing.requester_id == current_user.user_id:
                raise FriendServiceError(
                    status_code=409,
                    message="Friend request is already pending.",
                    code="REQUEST_ALREADY_PENDING",
                )
            raise FriendServiceError(
                status_code=409,
                message="This peer has already sent you a friend request. Respond to it instead.",
                code="INCOMING_REQUEST_EXISTS",
            )
        # Re-open a rejected edge cleanly in the current requester -> receiver direction.
        existing.requester_id = current_user.user_id
        existing.receiver_id = target.user_id
        existing.status = "pending"
        existing.created_at = datetime.now(UTC)
        friendship = existing
    else:
        friendship = Friendship(
            requester_id=current_user.user_id,
            receiver_id=target.user_id,
            status="pending",
        )
        db.add(friendship)

    try:
        await db.commit()
        await db.refresh(friendship)
    except IntegrityError as exc:
        await db.rollback()
        raise FriendServiceError(
            status_code=409,
            message="A friendship or pending request already exists with this peer.",
            code="FRIEND_REQUEST_CONFLICT",
        ) from exc

    return _to_friend_action(friendship, target)


async def list_friends(
    db: AsyncSession,
    current_user: User,
) -> FriendsListResponse:
    """Return bidirectional accepted friends and pending incoming/outgoing requests."""
    rows = (
        await db.scalars(
            select(Friendship).where(
                and_(
                    or_(
                        Friendship.requester_id == current_user.user_id,
                        Friendship.receiver_id == current_user.user_id,
                    ),
                    Friendship.status.in_(("accepted", "pending")),
                )
            )
        )
    ).all()

    peer_ids = {
        row.receiver_id if row.requester_id == current_user.user_id else row.requester_id
        for row in rows
    }

    users_by_id: dict[UUID, User] = {}
    if peer_ids:
        peer_users = (
            await db.scalars(select(User).where(User.user_id.in_(peer_ids)))
        ).all()
        users_by_id = {u.user_id: u for u in peer_users}

    friends: list[FriendSummaryResponse] = []
    incoming_requests: list[FriendSummaryResponse] = []
    outgoing_requests: list[FriendSummaryResponse] = []

    for row in rows:
        is_requester = row.requester_id == current_user.user_id
        peer_id = row.receiver_id if is_requester else row.requester_id
        peer = users_by_id.get(peer_id)
        if peer is None:
            continue

        item = _to_friend_summary(row, peer)
        if row.status == "accepted":
            friends.append(item)
        elif is_requester:
            outgoing_requests.append(item)
        else:
            incoming_requests.append(item)

    friends.sort(key=lambda item: item.name.lower())
    incoming_requests.sort(key=lambda item: item.created_at, reverse=True)
    outgoing_requests.sort(key=lambda item: item.created_at, reverse=True)

    return FriendsListResponse(
        friends=friends,
        incoming_requests=incoming_requests,
        outgoing_requests=outgoing_requests,
    )


async def respond_to_friend_request(
    db: AsyncSession,
    current_user: User,
    friendship_id: UUID,
    decision: FriendRequestDecision,
) -> FriendActionResponse:
    """Atomically accept or reject a pending incoming friend request."""
    updated = await db.scalar(
        update(Friendship)
        .where(
            Friendship.friendship_id == friendship_id,
            Friendship.receiver_id == current_user.user_id,
            Friendship.status == "pending",
        )
        .values(status=decision)
        .returning(Friendship)
    )

    if updated is None:
        existing = await db.scalar(
            select(Friendship).where(Friendship.friendship_id == friendship_id)
        )
        if existing is None:
            raise FriendServiceError(
                status_code=404,
                message="Friend request not found.",
                code="REQUEST_NOT_FOUND",
            )
        if existing.receiver_id != current_user.user_id:
            raise FriendServiceError(
                status_code=403,
                message="Only the recipient can respond to this friend request.",
                code="FORBIDDEN",
            )
        raise FriendServiceError(
            status_code=409,
            message="This friend request is no longer pending.",
            code="REQUEST_NOT_PENDING",
        )

    await db.commit()

    requester = await db.scalar(
        select(User).where(User.user_id == updated.requester_id)
    )
    if requester is None:
        raise FriendServiceError(
            status_code=404,
            message="Requester account no longer exists.",
            code="PEER_NOT_FOUND",
        )

    return _to_friend_action(updated, requester)


async def _find_job_ids_between_users(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
) -> set[UUID]:
    approval_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobApproval, JobApproval.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobApproval.worker_id)
            .where(
                or_(
                    and_(
                        Job.sender_user_id == user_a,
                        or_(
                            JobApproval.approver_user_id == user_b,
                            Worker.owner_user_id == user_b,
                        ),
                    ),
                    and_(
                        Job.sender_user_id == user_b,
                        or_(
                            JobApproval.approver_user_id == user_a,
                            Worker.owner_user_id == user_a,
                        ),
                    ),
                )
            )
        )
    ).all()

    worker_jobs = (
        await db.scalars(
            select(Job.job_id)
            .join(JobWorker, JobWorker.job_id == Job.job_id)
            .join(Worker, Worker.worker_id == JobWorker.worker_id)
            .where(
                or_(
                    and_(Job.sender_user_id == user_a, Worker.owner_user_id == user_b),
                    and_(Job.sender_user_id == user_b, Worker.owner_user_id == user_a),
                )
            )
        )
    ).all()

    return set(approval_jobs) | set(worker_jobs)


async def _reject_pending_jobs_between_users(
    db: AsyncSession,
    user_a: UUID,
    user_b: UUID,
) -> None:
    affected_job_ids = await _find_job_ids_between_users(db, user_a, user_b)
    if not affected_job_ids:
        return

    now = datetime.now(UTC)
    pair_worker_ids = select(Worker.worker_id).where(
        Worker.owner_user_id.in_((user_a, user_b))
    )

    await db.execute(
        update(JobApproval)
        .where(
            JobApproval.job_id.in_(affected_job_ids),
            JobApproval.decision == "pending",
            or_(
                JobApproval.approver_user_id.in_((user_a, user_b)),
                JobApproval.worker_id.in_(pair_worker_ids),
            ),
        )
        .values(decision="rejected", decided_at=now)
    )

    await db.execute(
        update(Job)
        .where(
            Job.job_id.in_(affected_job_ids),
            Job.status == "pending",
        )
        .values(status="rejected", completed_at=now)
    )


async def remove_friend_or_cancel_request(
    db: AsyncSession,
    current_user: User,
    friendship_id: UUID,
) -> str:
    """Unfriend an accepted peer (rejecting pending jobs/approvals) or cancel outgoing request."""
    friendship = await db.scalar(
        select(Friendship)
        .where(Friendship.friendship_id == friendship_id)
        .with_for_update()
    )
    if friendship is None:
        raise FriendServiceError(
            status_code=404,
            message="Friendship not found.",
            code="FRIENDSHIP_NOT_FOUND",
        )
    if (
        friendship.requester_id != current_user.user_id
        and friendship.receiver_id != current_user.user_id
    ):
        raise FriendServiceError(
            status_code=403,
            message="You do not belong to this friendship.",
            code="FORBIDDEN",
        )

    if friendship.status == "pending":
        if friendship.requester_id != current_user.user_id:
            raise FriendServiceError(
                status_code=403,
                message="Only the sender can cancel a pending outgoing request.",
                code="FORBIDDEN",
            )
        await db.delete(friendship)
        await db.commit()
        return "Friend request cancelled"

    if friendship.status == "accepted":
        await _reject_pending_jobs_between_users(
            db,
            friendship.requester_id,
            friendship.receiver_id,
        )
        await db.delete(friendship)
        await db.commit()
        return "Friend removed"

    raise FriendServiceError(
        status_code=409,
        message="Rejected friend requests cannot be removed.",
        code="REQUEST_NOT_PENDING",
    )
