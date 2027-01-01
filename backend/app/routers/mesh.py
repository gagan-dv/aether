from fastapi import APIRouter, Depends, HTTPException, status

from app.core.config import get_settings
from app.core.security import TokenClaims
from app.models.user import User
from app.routers.auth import require_auth
from app.schemas.mesh import MeshAuthKeyResponse
from app.services.headscale_service import mint_headscale_auth_key, validate_headscale_url

router = APIRouter(prefix="/api/v1/mesh", tags=["mesh"])


@router.post("/auth-key", response_model=MeshAuthKeyResponse)
async def issue_mesh_auth_key(
    _auth: tuple[User, TokenClaims] = Depends(require_auth),
) -> MeshAuthKeyResponse:
    """Mint a short-lived, single-use Headscale pre-auth key for silent node enrollment."""
    settings = get_settings()
    raw_url = (settings.headscale_url or "").strip()
    raw_api_key = (settings.headscale_api_key or "").strip()
    if not raw_url or not raw_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Self-hosted Headscale mesh is not configured on this control plane.",
        )
    if validate_headscale_url(raw_url) is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="HEADSCALE_URL is invalid on this control plane.",
        )

    minted = await mint_headscale_auth_key(
        headscale_url=raw_url,
        headscale_api_key=raw_api_key,
        headscale_user_id=settings.headscale_user_id,
        headscale_user=settings.headscale_user,
    )
    if minted is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to mint Headscale mesh auth key right now.",
        )
    return MeshAuthKeyResponse(
        login_server=minted.login_server,
        auth_key=minted.auth_key,
        expires_at=minted.expires_at,
    )
