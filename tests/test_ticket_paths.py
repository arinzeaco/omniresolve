"""Billing vs triage routing, persisted to SQLite."""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from langchain_ollama import ChatOllama

from app.db.base import Base
from app.models.item import Item
from app.services.ticket_processing import process_ticket_text


def _fake_invoke(self, prompt, **kwargs):
    text = prompt if isinstance(prompt, str) else str(prompt)
    lower = text.lower()
    mock = MagicMock()
    if "classify the ticket as exactly one label" in lower:
        ticket = lower.rsplit("ticket:", 1)[-1]
        if any(word in ticket for word in ("debit", "refund", "invoice", "charged")):
            mock.content = "BILLING"
        else:
            mock.content = "TRIAGE"
    elif "classify this support ticket into exactly one category" in lower:
        mock.content = "LOGIN"
    elif "verify if this action actually fixes" in lower:
        mock.content = "YES"
    elif "summarize what was done" in lower:
        mock.content = "Ticket handled."
    else:
        mock.content = "reset password"
    return mock


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_billing_ticket_is_saved(db):
    ticket_text = "I was debited twice"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(db, ticket_text)
    assert result["ticket_type"] == "BILLING"
    row = db.query(Item).filter(Item.ticket_text == ticket_text).one()
    assert row.ticket_type == "BILLING"
    assert row.id == result["id"]


def test_triage_ticket_is_saved(db):
    ticket_text = "I cannot log in to my account"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(db, ticket_text)
    assert result["ticket_type"] == "TRIAGE"
    row = db.query(Item).filter(Item.ticket_text == ticket_text).one()
    assert row.ticket_type == "TRIAGE"
    assert row.id == result["id"]
