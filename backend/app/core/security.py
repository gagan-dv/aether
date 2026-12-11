from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
from pwdlib import PasswordHash

from app.core.config import get_settings

_password_hash = PasswordHash.recommended()


class InvalidTokenError(Exception):
    """Raised when an access token is invalid, malformed, or expired."""


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """Validated JWT claims extracted from a Bearer access token."""

    user_id: UUID
    jti: str
    expires_at: datetime


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2 via pwdlib."""
    return _password_hash.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2 hash."""
    return _password_hash.verify(password, password_hash)


def create_access_token(
    user_id: UUID,
    expires_delta: timedelta | None = None,
) -> tuple[str, str, datetime]:
    """Sign a JWT access token containing subject, unique jti, and UTC expiry."""
    settings = get_settings()
    now = datetime.now(UTC)
    expire = now + (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=settings.jwt_expire_minutes)
    )
    jti = uuid4().hex
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    return token, jti, expire


def decode_access_token(token: str) -> TokenClaims:
    """Decode and validate a signed JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "jti", "exp"]},
        )
        user_id = UUID(str(payload["sub"]))
        jti = str(payload["jti"])
        exp_ts = int(payload["exp"])
        expires_at = datetime.fromtimestamp(exp_ts, tz=UTC)
        return TokenClaims(user_id=user_id, jti=jti, expires_at=expires_at)
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise InvalidTokenError("Invalid or expired authentication token.") from exc
