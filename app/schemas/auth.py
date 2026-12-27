"""Auth request and response shapes."""

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    """Body for POST /auth/login."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [{"email": "admin@example.com", "password": "changethis"}]
        },
    )

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=100)


class RegisterRequest(BaseModel):
    """Body for POST /auth/register. This creates a personal account."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=100)


class Token(BaseModel):
    """JWT returned after a successful staff login."""

    access_token: str
    token_type: str = "bearer"
    company_id: int | None = None
    api_key: str | None = None
    role: str | None = None
