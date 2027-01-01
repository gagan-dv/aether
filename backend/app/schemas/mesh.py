from pydantic import BaseModel


class MeshAuthKeyResponse(BaseModel):
    """Ephemeral Headscale pre-auth key issued to an authenticated worker node."""

    login_server: str
    auth_key: str
    expires_at: str
