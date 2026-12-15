from fastapi import APIRouter, Depends, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import TokenClaims
from app.models.user import User
from app.schemas.auth import (
    AuthTokenResponse,
    LoginRequest,
    RegisterRequest,
    UpdateProfileRequest,
    UserResponse,
)
from app.services.auth_service import (
    AuthServiceError,
    authenticate_token,
    login_user,
    register_user,
    revoke_token,
    to_user_response,
    update_user_profile,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
_bearer_scheme = HTTPBearer(auto_error=False)


async def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> tuple[User, TokenClaims]:
    """FastAPI dependency validating a non-revoked Bearer JWT."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthServiceError(
            status_code=401,
            message="Authentication credentials were not provided.",
            code="NOT_AUTHENTICATED",
        )
    return await authenticate_token(db, credentials.credentials)


@router.post(
    "/register",
    response_model=AuthTokenResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    """Create a new user account and issue a human-readable Aether ID + JWT."""
    return await register_user(db, payload)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> AuthTokenResponse:
    """Authenticate email + password and issue a Bearer JWT."""
    return await login_user(db, payload)


@router.post("/logout")
async def logout(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Revoke the active Bearer JWT server-side."""
    _user, claims = auth
    await revoke_token(db, claims)
    return {"detail": "Logged out"}


@router.get("/me", response_model=UserResponse)
async def me(
    auth: tuple[User, TokenClaims] = Depends(require_auth),
) -> UserResponse:
    """Return the currently authenticated user profile."""
    user, _claims = auth
    return to_user_response(user)


@router.patch("/me", response_model=UserResponse)
async def update_me(
    payload: UpdateProfileRequest,
    auth: tuple[User, TokenClaims] = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    """Update the authenticated operator's display name."""
    user, _claims = auth
    return await update_user_profile(db, user, payload)
