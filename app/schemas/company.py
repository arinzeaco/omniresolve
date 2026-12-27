"""Company registration and chat request shapes."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class CompanyRegister(BaseModel):
    """Body for POST /companies/register."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=100)


class CompanyRegisterResponse(BaseModel):
    """New company plus a token for its first admin."""

    company_id: int
    name: str
    api_key: str
    created_at: datetime
    access_token: str
    token_type: str = "bearer"
    role: str = "admin"


class ChatRequest(BaseModel):
    """Body for POST /chat. api_key may be sent here or in X-API-Key."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=5000)
    api_key: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=255)
