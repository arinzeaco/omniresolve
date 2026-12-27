"""Ticket graph state and parsers that coerce model text into labels."""

import re
from enum import StrEnum
from typing import Annotated

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, field_validator


class TicketType(StrEnum):
    """Supervisor label. Unknown model text becomes TRIAGE."""

    BILLING = "BILLING"
    TRIAGE = "TRIAGE"


class TriageCategory(StrEnum):
    """Triage label. Unknown model text becomes OTHER."""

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
    """First word of the first line, letters and underscores only."""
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
    """BILLING or TRIAGE. Empty or unknown text is TRIAGE."""
    return parse_enum(raw, TICKET_TYPES, TicketType.TRIAGE)


def parse_triage_category(raw: str) -> str:
    """One triage category. Empty or unknown text is OTHER."""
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
    """State passed between nodes. `messages` accumulates via add_messages."""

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
    kb_context: str = ""
    ticket_id: int | None = None
    email: str = ""
    company_id: int | None = None
    user_id: int | None = None
    refund_amount: float | None = None
    refund_approved: bool = False
    skip_billing: bool = False
    verification_questions: str = ""
    verification_prompt: str = ""
    verification_answers: str = ""
    verification_history: str = ""
    verification_attempts: int = 0
    password_reply_accepted: bool = False
    password_reset_requested_at: str = ""
    password_reset_approved: bool = False
    password_escalated: bool = False
    tool_result: str = ""
    messages: Annotated[list[AnyMessage], add_messages] = Field(default_factory=list)

    # `before` so a long model reply is parsed down instead of failing max_length.
    @field_validator("ticket_type", mode="before")
    @classmethod
    def _coerce_ticket_type(cls, value: object) -> str:
        """Empty stays empty. Any other value becomes BILLING or TRIAGE."""
        if value is None or value == "":
            return ""
        if isinstance(value, TicketType):
            return value.value
        return parse_ticket_type(str(value))

    @field_validator("category", mode="before")
    @classmethod
    def _coerce_category(cls, value: object) -> str:
        """Empty stays empty. Any other value becomes a triage category or OTHER."""
        if value is None or value == "":
            return ""
        if isinstance(value, TriageCategory):
            return value.value
        return parse_triage_category(str(value))

    @field_validator("action_taken", mode="before")
    @classmethod
    def _coerce_action(cls, value: object) -> str:
        """Empty stays empty. Any other value is cut to a short verb phrase."""
        if value is None or value == "":
            return ""
        return parse_action(str(value))
