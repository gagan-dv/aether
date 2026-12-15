import re
import secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppServiceError
from app.core.security import (
    InvalidTokenError,
    TokenClaims,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models.revoked_token import RevokedToken
from app.models.user import User
from app.schemas.auth import (
    AuthTokenResponse,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
    UserResponse,
)

AETHER_ID_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


class AuthServiceError(AppServiceError):
    """Domain error raised during authentication flows."""


def normalize_email(email: str) -> str:
    """Normalize an email address for case-insensitive lookup."""
    return email.strip().lower()


def derive_node_label(name: str) -> str:
    """Derive a readable workstation node slug from an operator's display name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return f"{slug}-node" if slug else "local-node"


def to_user_response(user: User) -> UserResponse:
    """Map an ORM User row into the desktop-compatible UserResponse."""
    return UserResponse(
        id=str(user.user_id),
        name=user.name,
        email=user.email,
        aether_id=user.aether_id,
        node_label=derive_node_label(user.name),
        created_at=user.created_at,
    )


def _generate_candidate_aether_id() -> str:
    chunk_a = "".join(secrets.choice(AETHER_ID_ALPHABET) for _ in range(4))
    chunk_b = "".join(secrets.choice(AETHER_ID_ALPHABET) for _ in range(4))
    return f"AETH-{chunk_a}-{chunk_b}"


async def generate_unique_aether_id(db: AsyncSession) -> str:
    """Generate a collision-free human-readable Aether ID."""
    for _ in range(10):
        candidate = _generate_candidate_aether_id()
        existing = await db.scalar(
            select(User.user_id).where(User.aether_id == candidate)
        )
        if existing is None:
            return candidate
    raise AuthServiceError(
        status_code=500,
        message="Unable to allocate a unique Aether ID. Try again.",
        code="ID_ALLOCATION_FAILED",
    )


async def register_user(
    db: AsyncSession,
    payload: RegisterRequest,
) -> AuthTokenResponse:
    """Register a new operator with Argon2 password hash and unique Aether ID."""
    clean_name = payload.name.strip()
    if len(clean_name) < 2:
        raise AuthServiceError(
            status_code=422,
            message="Display name must be at least 2 characters.",
            code="VALIDATION_ERROR",
            field="name",
        )

    normalized_email = normalize_email(str(payload.email))
    existing_user_id = await db.scalar(
        select(User.user_id).where(User.email == normalized_email)
    )
    if existing_user_id is not None:
        raise AuthServiceError(
            status_code=409,
            message="Email already registered. Sign in instead.",
            code="EMAIL_EXISTS",
            field="email",
        )

    password_digest = hash_password(payload.password)

    for _attempt in range(5):
        aether_id = await generate_unique_aether_id(db)
        user = User(
            name=clean_name,
            email=normalized_email,
            password_hash=password_digest,
            aether_id=aether_id,
        )
        db.add(user)
        try:
            await db.commit()
            await db.refresh(user)
            access_token, _jti, _exp = create_access_token(user.user_id)
            return AuthTokenResponse(
                user=to_user_response(user),
                access_token=access_token,
            )
        except IntegrityError as exc:
            await db.rollback()
            err_msg = str(exc.orig).lower()
            if "email" in err_msg:
                raise AuthServiceError(
                    status_code=409,
                    message="Email already registered. Sign in instead.",
                    code="EMAIL_EXISTS",
                    field="email",
                ) from exc
            if "aether_id" in err_msg:
                continue
            raise

    raise AuthServiceError(
        status_code=500,
        message="Unable to complete registration. Please retry.",
        code="REGISTRATION_CONFLICT",
    )


async def login_user(
    db: AsyncSession,
    payload: LoginRequest,
) -> AuthTokenResponse:
    """Verify user credentials and issue a signed Bearer JWT."""
    normalized_email = normalize_email(str(payload.email))
    user = await db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AuthServiceError(
            status_code=401,
            message="Invalid email or password.",
            code="INVALID_CREDENTIALS",
        )

    access_token, _jti, _exp = create_access_token(user.user_id)
    return AuthTokenResponse(
        user=to_user_response(user),
        access_token=access_token,
    )


async def authenticate_token(
    db: AsyncSession,
    token: str,
) -> tuple[User, TokenClaims]:
    """Validate Bearer JWT signature, expiry, revocation status, and user record."""
    try:
        claims = decode_access_token(token)
    except InvalidTokenError as exc:
        raise AuthServiceError(
            status_code=401,
            message="Invalid or expired authentication token.",
            code="INVALID_TOKEN",
        ) from exc

    revoked = await db.scalar(
        select(RevokedToken.jti).where(RevokedToken.jti == claims.jti)
    )
    if revoked is not None:
        raise AuthServiceError(
            status_code=401,
            message="Token has been revoked.",
            code="TOKEN_REVOKED",
        )

    user = await db.scalar(select(User).where(User.user_id == claims.user_id))
    if user is None:
        raise AuthServiceError(
            status_code=401,
            message="Authenticated user no longer exists.",
            code="USER_NOT_FOUND",
        )

    return user, claims


async def update_user_profile(
    db: AsyncSession,
    current_user: User,
    payload: UpdateProfileRequest,
) -> UserResponse:
    """Update the authenticated operator's display name and persist it."""
    current_user.name = payload.name
    await db.commit()
    await db.refresh(current_user)
    return to_user_response(current_user)


async def revoke_token(db: AsyncSession, claims: TokenClaims) -> None:
    """Persist a JWT jti in revoked_tokens so subsequent requests fail."""
    existing = await db.scalar(
        select(RevokedToken.jti).where(RevokedToken.jti == claims.jti)
    )
    if existing is not None:
        return

    db.add(RevokedToken(jti=claims.jti, expires_at=claims.expires_at))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
