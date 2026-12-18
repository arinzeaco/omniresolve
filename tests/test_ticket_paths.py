"""Billing vs triage routing, HITL refunds, and knowledge-base context."""

from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from langchain_ollama import ChatOllama

from agent.graph import graph
from agent.nodes import MISSING_EMAIL_MESSAGE, TOOL_LOG
from app.db.base import Base
from app.models.company import Company  # noqa: F401 — register companies before create_all
from app.models.item import Item
from app.models.user import User
from app.services.ticket_processing import (
    approve_or_reject_refund,
    process_ticket_text,
    provide_ticket_email,
)

CALLER_EMAIL = "ada@example.com"


@pytest.fixture
def owner(db):
    """Personal account that owns the tickets these tests create."""
    user = User(
        email=CALLER_EMAIL,
        hashed_password="x",
        is_active=True,
        role="user",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _fake_invoke(self, prompt, **kwargs):
    """Stub ChatOllama by matching the prompt each node sends."""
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
    elif "explain the root cause" in lower:
        mock.content = "Authentication failed because the password is stale."
    else:
        mock.content = "reset password"
    return mock


@pytest.fixture
def db():
    """Isolated in-memory SQLite database for one test."""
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


@pytest.fixture(autouse=True)
def stub_qdrant():
    """Keep these tests off the real Qdrant process."""
    with (
        patch("agent.nodes._search_similar", return_value=[]) as search,
        patch("app.services.ticket_processing.upsert_ticket") as upsert,
    ):
        yield {"search": search, "upsert": upsert}


@pytest.fixture(autouse=True)
def clear_tool_log():
    """TOOL_LOG is process-global, so each test starts and ends empty."""
    TOOL_LOG.clear()
    yield
    TOOL_LOG.clear()


def test_billing_ticket_pauses_for_refund_approval(db, owner, stub_qdrant):
    """A billing ticket waits for staff and does not post or index a refund."""
    ticket_text = "I was debited twice"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(db, ticket_text, email=CALLER_EMAIL, user_id=owner.id)
    assert result["ticket_type"] == "BILLING"
    assert result["status"] == "pending_approval"
    row = db.query(Item).filter(Item.ticket_text == ticket_text).one()
    assert row.ticket_type == "BILLING"
    assert row.status == "pending_approval"
    assert row.id == result["id"]
    assert not any(entry["tool"] == "post_refund" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_triage_ticket_is_saved(db, owner, stub_qdrant):
    """A login ticket resolves, calls reset_password, and is indexed."""
    ticket_text = "I cannot log in to my account"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(db, ticket_text, email=CALLER_EMAIL, user_id=owner.id)
    assert result["ticket_type"] == "TRIAGE"
    row = db.query(Item).filter(Item.ticket_text == ticket_text).one()
    assert row.ticket_type == "TRIAGE"
    assert row.id == result["id"]
    assert row.status == "resolved"
    assert any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    assert any("reset_password" in (msg.get("content") or "") for msg in result["messages"])
    stub_qdrant["upsert"].assert_called_once()


def test_approved_refund_posts_and_resolves(db, owner, stub_qdrant):
    """Staff approval posts the refund, resolves the row, and indexes it."""
    ticket_text = "I was debited twice"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        pending = process_ticket_text(db, ticket_text, email=CALLER_EMAIL, user_id=owner.id)
        result = approve_or_reject_refund(db, pending["id"], approved=True, user_id=owner.id)
    assert result["status"] == "resolved"
    assert result["action_ok"] is True
    row = db.query(Item).filter(Item.id == pending["id"]).one()
    assert row.status == "resolved"
    assert any(entry["tool"] == "post_refund" for entry in TOOL_LOG)
    assert any("post_refund" in (msg.get("content") or "") for msg in result["messages"])
    stub_qdrant["upsert"].assert_called()


def test_rejected_refund_routes_back_to_diagnosis(db, owner, stub_qdrant):
    """A rejected refund is diagnosed and does not call post_refund."""
    ticket_text = "Please refund this duplicate invoice"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        pending = process_ticket_text(db, ticket_text, email=CALLER_EMAIL, user_id=owner.id)
        result = approve_or_reject_refund(db, pending["id"], approved=False, user_id=owner.id)
    assert pending["status"] == "pending_approval"
    assert result.get("diagnosis")
    assert not any(entry["tool"] == "post_refund" for entry in TOOL_LOG)
    assert any("Refund rejected" in (msg.get("content") or "") for msg in result["messages"])


def test_knowledge_base_appends_similar_tickets_before_diagnosis(db, owner, stub_qdrant):
    """Similar-ticket text is present in the diagnosis prompt."""
    stub_qdrant["search"].return_value = [
        {
            "ticket_id": 99,
            "ticket_text": "Password reset loop",
            "resolution": "Sent a password reset email",
        }
    ]
    captured: list[str] = []

    def capturing_invoke(self, prompt, **kwargs):
        """Record each prompt, then answer with the shared stub."""
        text = prompt if isinstance(prompt, str) else str(prompt)
        captured.append(text)
        return _fake_invoke(self, prompt, **kwargs)

    with patch.object(ChatOllama, "invoke", capturing_invoke):
        process_ticket_text(
            db,
            "I cannot log in to my account",
            email=CALLER_EMAIL,
            user_id=owner.id,
        )

    diagnosis_prompts = [prompt for prompt in captured if "root cause" in prompt.lower()]
    assert diagnosis_prompts
    assert "Sent a password reset email" in diagnosis_prompts[0]
    stub_qdrant["search"].assert_called()


def test_qdrant_upsert_and_search_in_memory():
    """Hash embeddings against in-memory Qdrant, then restore the module globals."""
    from qdrant_client import QdrantClient

    from app.services import qdrant_service as qs

    previous_client = qs._client
    previous_force = qs._force_hash
    previous_size = qs._vector_size
    qs._client = QdrantClient(":memory:")
    qs._force_hash = True
    qs._vector_size = None
    try:
        qs.ensure_collection()
        qs.upsert_ticket(1, "cannot log in to my account", "Sent a password reset email")
        hits = qs.search_similar("cannot sign in", top_k=3)
        assert hits
        assert hits[0]["ticket_id"] == 1
        assert hits[0]["resolution"] == "Sent a password reset email"
    finally:
        qs._client = previous_client
        qs._force_hash = previous_force
        qs._vector_size = previous_size


def _clear_graph_threads() -> None:
    """Ticket ids restart in each sqlite database. Drop leftover Postgres checkpoints."""
    with graph.checkpointer._cursor() as cur:
        cur.execute("DELETE FROM checkpoint_writes")
        cur.execute("DELETE FROM checkpoint_blobs")
        cur.execute("DELETE FROM checkpoints")


@pytest.fixture(autouse=True)
def clear_graph_threads():
    """Postgres checkpoints survive the process, so each test starts clean."""
    _clear_graph_threads()
    yield


def test_missing_email_asks_then_resumes(db, owner, stub_qdrant):
    """A missing email is a normal ask, and the reply continues the same thread."""
    ticket_text = "I was debited twice"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(db, ticket_text, user_id=owner.id)
        assert asked["message"] == MISSING_EMAIL_MESSAGE
        assert asked["summary"] == MISSING_EMAIL_MESSAGE
        assert asked["status"] == "processing"
        assert "pending_interrupt" not in asked
        resumed = provide_ticket_email(db, asked["id"], CALLER_EMAIL, user_id=owner.id)
    assert resumed["status"] == "pending_approval"
    assert resumed.get("pending_interrupt")
    assert resumed["pending_interrupt"][0].get("type") != "missing_data"
    row = db.query(Item).filter(Item.id == asked["id"]).one()
    assert row.email == CALLER_EMAIL
    assert row.status == "pending_approval"
    stub_qdrant["upsert"].assert_not_called()


def test_email_is_saved_before_a_later_node_fails(db, owner, stub_qdrant):
    """The resume write commits before diagnosis or billing runs."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(db, "I cannot log in to my account", user_id=owner.id)

    def fail_later(self, prompt, **kwargs):
        raise RuntimeError("later step failed")

    with patch.object(ChatOllama, "invoke", fail_later):
        with pytest.raises(RuntimeError, match="later step failed"):
            provide_ticket_email(db, asked["id"], CALLER_EMAIL, user_id=owner.id)
    row = db.query(Item).filter(Item.id == asked["id"]).one()
    assert row.email == CALLER_EMAIL
