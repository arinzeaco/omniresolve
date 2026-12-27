"""User request and response shapes."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class StaffInviteRequest(BaseModel):
    """Body for POST /companies/users/invite. The staff member chooses their own password."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(min_length=3, max_length=255)


class InviteAccept(BaseModel):
    """Body for POST /companies/invites/{token}/accept."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    password: str = Field(min_length=8, max_length=100)


class UserCreate(BaseModel):
    """Create a staff user. Password is hashed before it is stored."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=100)


class UserUpdate(BaseModel):
    """Partial update — every field is optional."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str | None = Field(default=None, min_length=3, max_length=255)
    password: str | None = Field(default=None, min_length=8, max_length=100)
    is_active: bool | None = None


class UserResponse(BaseModel):
    """Public staff shape. Never includes hashed_password."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: int
    email: str
    is_active: bool
    company_id: int | None = None
    role: str = "staff"
    activated_at: datetime | None = None
