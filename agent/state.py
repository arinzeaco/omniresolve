import re
from enum import StrEnum
from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, field_validator


class TicketType(StrEnum):
    BILLING = "BILLING"
    TRIAGE = "TRIAGE"


class TriageCategory(StrEnum):
    LOGIN = "LOGIN"
    PAYMENT = "PAYMENT"
    ACCOUNT = "ACCOUNT"
    BUG = "BUG"
    OTHER = "OTHER"


TICKET_TYPES = tuple(member.value for member in TicketType)
TRIAGE_CATEGORIES = tuple(member.value for member in TriageCategory)

ACTION_MAX_WORDS = 6
ACTION_MAX_LENGTH = 80

_LABEL = re.compile(r"\b(" + "|".join(TICKET_TYPES + TRIAGE_CATEGORIES) + r")\b")
_NON_LABEL = re.compile(r"[^A-Z_]")


def _first_token(raw: str) -> str:
    first_line = raw.strip().upper().splitlines()[0] if raw.strip() else ""
    if not first_line:
        return ""
    return _NON_LABEL.sub("", first_line.split()[0])


def parse_enum(raw: str, allowed: tuple[str, ...], default: str) -> str:
    """Map messy LLM text onto one allowed label."""
    text = (raw or "").strip().upper()
    if not text:
        return default
    token = _first_token(text)
    if token in allowed:
        return token
    for match in _LABEL.finditer(text):
        if match.group(1) in allowed:
            return match.group(1)
    return default


def parse_ticket_type(raw: str) -> str:
    return parse_enum(raw, TICKET_TYPES, TicketType.TRIAGE)


def parse_triage_category(raw: str) -> str:
    return parse_enum(raw, TRIAGE_CATEGORIES, TriageCategory.OTHER)


def parse_action(raw: str) -> str:
    """Keep a short verb phrase; drop paragraphs and labels."""
    text = (raw or "").strip().strip("\"'`")
    if not text:
        return ""
    text = text.splitlines()[0].strip()
    if ":" in text:
        label, rest = text.split(":", 1)
        if rest.strip() and len(label.split()) <= 2:
            text = rest.strip()
    text = text.rstrip(".!; ").strip()
    words = text.split()
    if len(words) > ACTION_MAX_WORDS:
        text = " ".join(words[:ACTION_MAX_WORDS])
    return text[:ACTION_MAX_LENGTH]


class TicketState(BaseModel):
    ticket_text: str = Field(description="Raw ticket text from the user")
    category: str = Field(
        default="",
        description="LOGIN | PAYMENT | ACCOUNT | BUG | OTHER",
        max_length=16,
    )
    diagnosis: str = ""
    action_taken: str = Field(
        default="",
        description="Short verb phrase, not a paragraph",
        max_length=ACTION_MAX_LENGTH,
    )
    action_ok: bool = False
    retry_count: int = 0
    reflection: str = ""
    ticket_type: str = Field(
        default="",
        description="BILLING | TRIAGE",
        max_length=16,
    )
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)

    @field_validator("ticket_type", mode="before")
    @classmethod
    def _coerce_ticket_type(cls, value: object) -> str:
        if value is None or value == "":
            return ""
        if isinstance(value, TicketType):
            return value.value
        return parse_ticket_type(str(value))

    @field_validator("category", mode="before")
    @classmethod
    def _coerce_category(cls, value: object) -> str:
        if value is None or value == "":
            return ""
        if isinstance(value, TriageCategory):
            return value.value
        return parse_triage_category(str(value))

    @field_validator("action_taken", mode="before")
    @classmethod
    def _coerce_action(cls, value: object) -> str:
        if value is None or value == "":
            return ""
        return parse_action(str(value))
