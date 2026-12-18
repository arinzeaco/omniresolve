"""Item request and response shapes."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ItemBase(BaseModel):
    """Fields shared by create and response models."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    ticket_text: str = Field(min_length=1, max_length=5000)
    ticket_type: str = Field(min_length=1, max_length=50)
    category: str | None = Field(default=None, max_length=100)
    diagnosis: str | None = Field(default=None, max_length=2000)
    action: str | None = Field(default=None, max_length=2000)
    summary: str | None = Field(default=None, max_length=2000)
    status: str | None = Field(default=None, max_length=50)
    timestamp: datetime | None = Field(default=None)


class ItemCreate(BaseModel):
    """Body for POST /items/. Other fields are generated from ticket_text."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={"examples": [{"ticket_text": "I Was debited twice"}]},
    )

    ticket_text: str = Field(
        min_length=1,
        max_length=5000,
        examples=["I Was debited twice"],
    )
    email: str | None = Field(default=None, max_length=255)

    @model_validator(mode="before")
    @classmethod
    def coerce_ticket_text(cls, data):
        """Accept a raw string, or a one-key body whose value is a placeholder."""
        if isinstance(data, str):
            return {"ticket_text": data}
        if isinstance(data, dict) and "ticket_text" not in data and len(data) == 1:
            key, value = next(iter(data.items()))
            if value in (None, "", "string"):
                return {"ticket_text": key}
        return data


class ItemUpdate(BaseModel):
    """Body for PATCH /items/{id}. Every field is optional."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    ticket_text: str | None = Field(default=None, min_length=1, max_length=5000)
    ticket_type: str | None = Field(default=None, min_length=1, max_length=50)
    category: str | None = Field(default=None, max_length=100)
    diagnosis: str | None = Field(default=None, max_length=2000)
    action: str | None = Field(default=None, max_length=2000)
    summary: str | None = Field(default=None, max_length=2000)
    status: str | None = Field(default=None, max_length=50)
    timestamp: datetime | None = Field(default=None)


class ItemResponse(ItemBase):
    """Public item shape returned by the API."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: int
    email: str | None = None
    company_id: int | None = None
    user_id: int | None = None


class ItemSubmitResponse(ItemResponse):
    """POST /tickets/ body: persisted item plus graph result fields."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")

    action_taken: str | None = None
    action_ok: bool | None = None
    message: str | None = None
    messages: list = Field(default_factory=list)
