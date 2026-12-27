"""Billing vs triage routing, HITL refunds, and knowledge-base context."""

import os
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from langchain_ollama import ChatOllama

from agent.graph import graph
from agent.nodes import MISSING_EMAIL_MESSAGE, TOOL_LOG, _utcnow
from app.db.base import Base
from app.models.company import Company  # noqa: F401 — register companies before create_all
from app.models.item import Item, TicketStatus
from app.models.user import User
from app.services.ticket_processing import (
    approve_or_reject_password_reset,
    approve_or_reject_refund,
    process_ticket_text,
    provide_password_answers,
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


def test_login_ticket_asks_before_any_reset_email(db, owner, stub_qdrant):
    """A login ticket asks the generated questions and does not email yet."""
    ticket_text = "I cannot log in to my account"
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(db, ticket_text, email=CALLER_EMAIL, user_id=owner.id)
    assert result["ticket_type"] == "TRIAGE"
    assert result["status"] == "processing"
    assert "pending_interrupt" not in result
    assert result["message"]
    row = db.query(Item).filter(Item.ticket_text == ticket_text).one()
    assert row.ticket_type == "TRIAGE"
    assert row.status == "processing"
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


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


def _memory_qdrant():
    """In-memory Qdrant with hash vectors. Caller restores the previous globals."""
    from qdrant_client import QdrantClient

    from app.services import qdrant_service as qs

    previous = (qs._client, qs._force_hash, qs._vector_size)
    qs._client = QdrantClient(":memory:")
    qs._force_hash = True
    qs._vector_size = None
    qs.ensure_collection()
    return qs, previous


def _restore_qdrant(qs, previous) -> None:
    qs._client, qs._force_hash, qs._vector_size = previous


def test_qdrant_upsert_and_search_in_memory():
    """Hash embeddings against in-memory Qdrant, then restore the module globals."""
    qs, previous = _memory_qdrant()
    try:
        qs.upsert_ticket(1, "cannot log in to my account", "Sent a password reset email")
        hits = qs.search_similar("cannot sign in", top_k=3)
        assert hits
        assert hits[0]["ticket_id"] == 1
        assert hits[0]["resolution"] == "Sent a password reset email"
    finally:
        _restore_qdrant(qs, previous)


def test_search_reranks_by_rating_and_hides_weak_points():
    """A higher rating outranks an equal cosine match. A rating under 0.3 drops out."""
    qs, previous = _memory_qdrant()
    try:
        text = "cannot log in to my account"
        qs.upsert_ticket(1, text, "Asked again", rating=0.4, csat_score=3)
        qs.upsert_ticket(2, text, "Sent a reset", rating=1.0, csat_score=5)
        qs.upsert_ticket(3, text, "Old weak fix", rating=0.2, csat_score=1)
        hits = qs.search_similar(text, top_k=3)
        assert [hit["ticket_id"] for hit in hits] == [2, 1]
        assert hits[0]["final_score"] == pytest.approx(
            0.7 * hits[0]["score"] + 0.3 * hits[0]["rating"]
        )
        assert hits[0]["csat_score"] == 5
        stored = qs.get_client().retrieve(
            collection_name=qs.settings.qdrant_collection,
            ids=[1],
            with_payload=True,
        )
        assert stored[0].payload["csat_score"] == 3
        assert qs.mark_resolution_helpful(1) == pytest.approx(0.5)
        assert qs.mark_resolution_helpful(2) == pytest.approx(1.0)
        assert qs.mark_resolution_helpful(99) is None
    finally:
        _restore_qdrant(qs, previous)


def test_search_returns_a_weak_rating_when_it_is_the_only_hit():
    """A rating under 0.3 is still returned when nothing stronger was retrieved."""
    qs, previous = _memory_qdrant()
    try:
        qs.upsert_ticket(4, "printer jam on floor 2", "Replaced the tray", rating=0.2)
        hits = qs.search_similar("printer jam on floor 2", top_k=3)
        assert [hit["ticket_id"] for hit in hits] == [4]
        assert hits[0]["rating"] == pytest.approx(0.2)
    finally:
        _restore_qdrant(qs, previous)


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


def _to_password_approval(db, owner):
    """Walk a login ticket to the staff pause. No reset email has been sent."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        pending = provide_password_answers(
            db,
            asked["id"],
            f"The account email is {CALLER_EMAIL}",
            user_id=owner.id,
        )
    return pending


def test_password_reset_sends_only_after_staff_verify_identity(db, owner, stub_qdrant):
    """Staff must confirm identity. The Resend tool runs only on that approval."""
    pending = _to_password_approval(db, owner)
    assert pending["status"] == "pending_approval"
    assert pending["action"] == "reset password"
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    with pytest.raises(HTTPException) as denied:
        approve_or_reject_password_reset(
            db, pending["id"], approved=True, identity_verified=False, user_id=owner.id
        )
    assert denied.value.status_code == 400
    held = db.query(Item).filter(Item.id == pending["id"]).one()
    assert held.status == "pending_approval"
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    with (
        patch.dict(os.environ, {"RESEND_API_KEY": "re_test"}),
        patch("agent.nodes.resend.Emails.send", return_value={"id": "email_1"}) as send,
        patch.object(ChatOllama, "invoke", _fake_invoke),
    ):
        result = approve_or_reject_password_reset(
            db, pending["id"], approved=True, identity_verified=True, user_id=owner.id
        )
    send.assert_called_once()
    assert send.call_args.args[0]["to"] == [CALLER_EMAIL]
    assert "html" not in send.call_args.args[0]
    assert result["status"] == "resolved"
    assert any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_called()


def test_unknown_email_asks_again_then_a_match_can_wait_for_staff(db, owner, stub_qdrant):
    """An address we have never stored is rejected in the chat, and the right one continues."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        retry = provide_password_answers(
            db, asked["id"], "Please use other@example.com instead", user_id=owner.id
        )
        assert retry["status"] == "processing"
        assert retry["action"] == "verify identity"
        assert "pending_interrupt" not in retry
        assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
        pending = provide_password_answers(
            db,
            asked["id"],
            f"The account email is {CALLER_EMAIL}",
            user_id=owner.id,
        )
    assert pending["status"] == "pending_approval"
    assert pending["action"] == "reset password"
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_known_email_for_another_account_asks_again(db, owner, stub_qdrant):
    """An address on file that is not this ticket's email does not open approval."""
    db.add(
        Item(
            ticket_text="Older order question",
            ticket_type="TRIAGE",
            email="other@example.com",
            user_id=owner.id,
            status=TicketStatus.OPEN,
        )
    )
    db.commit()
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        result = provide_password_answers(
            db, asked["id"], "My email is other@example.com", user_id=owner.id
        )
    assert result["status"] == "processing"
    assert result["action"] == "verify identity"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_unclear_password_reply_asks_the_question_again(db, owner, stub_qdrant):
    """A reply with no account email stays in the conversation."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        result = provide_password_answers(db, asked["id"], "I like pizza", user_id=owner.id)
    assert result["status"] == "processing"
    assert result["action"] == "verify identity"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_repeated_bad_password_replies_escalate(db, owner, stub_qdrant):
    """Three replies that never confirm the account stop the reset with no approval."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        first = provide_password_answers(db, asked["id"], "hello", user_id=owner.id)
        second = provide_password_answers(db, asked["id"], "still no", user_id=owner.id)
        result = provide_password_answers(db, asked["id"], "nope", user_id=owner.id)
    assert first["status"] == "processing"
    assert first["action"] == "verify identity"
    assert "pending_interrupt" not in first
    assert second["status"] == "processing"
    assert second["action"] == "verify identity"
    assert "pending_interrupt" not in second
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    assert result["status"] == "open"
    assert result["action"] == "escalate password reset"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_answers_that_contradict_context_escalate(db, owner, stub_qdrant):
    """A matching email with a contradicting fact never opens staff approval."""
    stub_qdrant["search"].return_value = [
        {
            "ticket_id": 99,
            "ticket_text": "Last order 1001",
            "resolution": "Reset after the order number matched",
        }
    ]

    def mismatch_invoke(self, prompt, **kwargs):
        text = prompt if isinstance(prompt, str) else str(prompt)
        if "reply mismatch if an answer contradicts" in text.lower():
            mock = MagicMock()
            mock.content = "MISMATCH"
            return mock
        return _fake_invoke(self, prompt, **kwargs)

    with patch.object(ChatOllama, "invoke", mismatch_invoke):
        asked = process_ticket_text(
            db, "I cannot log in to my account", email=CALLER_EMAIL, user_id=owner.id
        )
        result = provide_password_answers(
            db,
            asked["id"],
            f"The account email is {CALLER_EMAIL}. My last order was 9999.",
            user_id=owner.id,
        )
    assert result["status"] == "open"
    assert result["action"] == "escalate password reset"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_suspicious_password_request_skips_approval(db, owner, stub_qdrant):
    """A locked account or a new device is escalated before any staff pause."""
    with patch.object(ChatOllama, "invoke", _fake_invoke):
        result = process_ticket_text(
            db,
            "My account is locked after a login from a new device",
            email=CALLER_EMAIL,
            user_id=owner.id,
        )
    assert result["status"] == "open"
    assert result["action"] == "escalate password reset"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
    stub_qdrant["upsert"].assert_not_called()


def test_password_reset_approval_expires_after_15_minutes(db, owner, stub_qdrant):
    """A late approval does not send the email."""
    pending = _to_password_approval(db, owner)
    later = _utcnow() + timedelta(minutes=16)
    with (
        patch("agent.nodes._utcnow", return_value=later),
        patch.object(ChatOllama, "invoke", _fake_invoke),
    ):
        result = approve_or_reject_password_reset(
            db, pending["id"], approved=True, identity_verified=True, user_id=owner.id
        )
    assert result["status"] == "open"
    assert result["action"] == "reset password"
    assert "pending_interrupt" not in result
    assert not any(entry["tool"] == "reset_password" for entry in TOOL_LOG)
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
