from datetime import datetime

from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    """Payload to create a new Aether user account."""

    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    """Payload to authenticate an existing Aether user."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UpdateProfileRequest(BaseModel):
    """Payload to update the authenticated operator's display name."""

    name: str = Field(min_length=1, max_length=120)

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: object) -> str:
        if not isinstance(value, str):
            raise ValueError("Display name must be a string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Display name cannot be blank.")
        if len(cleaned) > 120:
            raise ValueError("Display name must be at most 120 characters.")
        return cleaned


class UserResponse(BaseModel):
    """Serialized operator identity matching the desktop client User contract."""

    id: str
    name: str
    email: str
    aether_id: str
    node_label: str
    created_at: datetime


class AuthTokenResponse(BaseModel):
    """Authentication response carrying operator identity and Bearer JWT."""

    user: UserResponse
    access_token: str
    token_type: str = "bearer"


class HealthResponse(BaseModel):
    """Liveness response for control-plane health checks."""

    status: str
    service: str
