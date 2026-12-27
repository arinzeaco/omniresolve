"""Document upload and widget chat shapes."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class DocumentResponse(BaseModel):
    """PDF metadata. The storage key stays on the server."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: int
    filename: str
    status: str
    widget_enabled: bool
    version: int
    error: str | None = None
    company_id: int | None = None
    user_id: int | None = None
    created_at: datetime


class WidgetKeyCreated(BaseModel):
    """Returned once, when a widget key is created or regenerated."""

    api_key: str
    prefix: str


class WidgetKeyStatus(BaseModel):
    """Active key hint. The full key is not included."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    prefix: str
    created_at: datetime


class WidgetChatRequest(BaseModel):
    """Body for POST /widget/chat. api_key may be sent here or in X-API-Key."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=2000)
    api_key: str | None = Field(default=None, max_length=64)


class WidgetChatResponse(BaseModel):
    """A document answer. This response is not stored."""

    answer: str
    source: str | None = None
    page: int | None = None
    filename: str | None = None
    document_id: int | None = None
