"""Run the ticket graph and persist an item."""

from contextvars import ContextVar

from fastapi import HTTPException, status
from fastapi.encoders import jsonable_encoder
from langchain_core.messages import AIMessage
from langgraph.types import Command
from sqlalchemy.orm import Session

from agent.graph import graph
from agent.nodes import approval_expired, extract_amount, post_refund
from agent.state import ACTION_MAX_LENGTH
from app import crud
from app.models.item import Item, TicketStatus
from app.services.qdrant_service import upsert_ticket, search_similar, update_ticket_score

# The request session, so validate_email_node can commit on this same database.
_ticket_db: ContextVar[Session | None] = ContextVar("ticket_db", default=None)


def _text(value: object, max_length: int) -> str | None:
    """Strip text and cap it. Blank input stays None so the column stays NULL."""
    if not value:
        return None
    text = str(value).strip()
    return text[:max_length] if text else None


def _message_content(message: object) -> str | None:
    """Read content from a LangChain message or a plain dict."""
    if message is None:
        return None
    if hasattr(message, "content"):
        content = getattr(message, "content", None)
        return str(content) if content is not None else None
    if isinstance(message, dict):
        content = message.get("content")
        return str(content) if content is not None else None
    return str(message)


def graph_response(result: dict) -> dict:
    """JSON-safe graph result. `__interrupt__` is returned as `pending_interrupt`."""
    payload = dict(result)
    interrupts = payload.pop("__interrupt__", None)
    messages = payload.get("messages") or []
    payload["messages"] = [
        {
            "type": getattr(message, "type", message.__class__.__name__),
            "content": getattr(message, "content", message),
        }
        if hasattr(message, "content")
        else message
        for message in messages
    ]
    if interrupts:
        payload["pending_interrupt"] = [
            getattr(item, "value", item) for item in interrupts
        ]
    return jsonable_encoder(payload)


def _is_interrupted(result: dict) -> bool:
    """True when LangGraph paused and left `__interrupt__` on the result."""
    return bool(result.get("__interrupt__"))


def _sync_item(
    db: Session, item: Item, result: dict, ticket_status: TicketStatus
) -> Item:
    """Copy the graph fields the items row stores, set status, and commit."""
    ticket_type = _text(result.get("ticket_type"), 50)
    if ticket_type:
        item.ticket_type = ticket_type
    # Absent keys are left alone so an early email write cannot blank later fields.
    if "category" in result:
        item.category = _text(result.get("category"), 100)
    if "diagnosis" in result:
        item.diagnosis = _text(result.get("diagnosis"), 2000)
    if "action_taken" in result:
        item.action = _text(result.get("action_taken"), ACTION_MAX_LENGTH)
    if "messages" in result:
        messages = result.get("messages") or []
        last = messages[-1] if messages else None
        item.summary = _text(_message_content(last), 2000)
    if "email" in result:
        email = _text(result.get("email"), 255)
        if email:
            item.email = email
    item.status = ticket_status
    db.commit()
    db.refresh(item)
    return item


def _resolution_text(item: Item) -> str:
    """Diagnosis, action, and summary for Qdrant. Falls back to the word resolved."""
    parts = [item.diagnosis, item.action, item.summary]
    return " ".join(part for part in parts if part) or (item.action or "resolved")


def _index_resolved(item: Item) -> None:
    """Copy a resolved ticket into Qdrant. Other statuses are skipped."""
    if item.status != TicketStatus.RESOLVED:
        return
    try:
        hits = search_similar(
            item.ticket_text,
            top_k=3,
            exclude_ticket_id=item.id,
            company_id=item.company_id,
        )
    except Exception:
        # A search failure must not skip storing this resolution.
        hits = []
    for hit in hits:
        # Downgrade only if staff confirmed repeat OR customer gave low CSAT.
        should_downgrade = (
            hit.get("score", 0) > 0.85
            and (
                item.staff_confirmed_repeat
                or (item.csat_score is not None and item.csat_score <= 2)
            )
        )
        if not should_downgrade:
            continue
        try:
            update_ticket_score(
                ticket_id=hit["ticket_id"],
                rating=max(0.0, hit.get("rating", 1.0) - 0.2),
                reopen_count=hit.get("reopen_count", 0) + 1,
                last_relapse=None,
            )
        except Exception:
            continue
    try:
        upsert_ticket(
            item.id,
            item.ticket_text,
            _resolution_text(item),
            company_id=item.company_id,
            csat_score=item.csat_score,
        )
    except Exception:
        # Ticket is already in Postgres; vector index is best-effort.
        pass


def _payload(item: Item, result: dict) -> dict:
    """Graph JSON, with the committed row winning on overlapping fields."""
    payload = graph_response(result)
    payload.update(
        {
            "id": item.id,
            "ticket_text": item.ticket_text,
            "ticket_type": item.ticket_type,
            "category": item.category,
            "diagnosis": item.diagnosis,
            "action": item.action,
            "summary": item.summary,
            "email": item.email,
            "company_id": item.company_id,
            "user_id": item.user_id,
            "status": item.status,
            "timestamp": item.timestamp,
        }
    )
    return jsonable_encoder(payload)


def _invoke(db: Session, graph_input, config: dict):
    """Run the graph with the request session visible to validate_email_node."""
    token = _ticket_db.set(db)
    try:
        return graph.invoke(graph_input, config)
    finally:
        _ticket_db.reset(token)


def _interrupt_values(result: dict) -> list:
    values = []
    for item in result.get("__interrupt__") or []:
        values.append(getattr(item, "value", item))
    return values


def _interrupt_of_type(result: dict, kind: str) -> dict | None:
    """The first pause whose payload type is `kind`."""
    for value in _interrupt_values(result):
        if isinstance(value, dict) and value.get("type") == kind:
            return value
    return None


def _missing_data(result: dict) -> dict | None:
    """The email ask, when this pause is not the staff refund gate."""
    return _interrupt_of_type(result, "missing_data")


def _missing_email_response(db: Session, item: Item, result: dict, missing: dict) -> dict:
    """Return the ask as a normal reply. Do not use the staff pending_interrupt path."""
    message = str(missing.get("message") or "").strip()
    visible = {key: value for key, value in result.items() if key != "__interrupt__"}
    visible["messages"] = [AIMessage(content=message)]
    item = _sync_item(db, item, visible, TicketStatus.PROCESSING)
    payload = _payload(item, visible)
    payload["message"] = message
    payload.pop("pending_interrupt", None)
    return payload


def _finish(db: Session, item: Item, result: dict) -> dict:
    """Persist a finished graph run, a refund pause, or an email ask."""
    if _is_interrupted(result):
        missing = _missing_data(result)
        if missing is not None:
            return _missing_email_response(db, item, result, missing)
        verification = _interrupt_of_type(result, "password_verification")
        if verification is not None:
            return _missing_email_response(db, item, result, verification)
        if _interrupt_of_type(result, "password_reset_approval") is not None:
            item = _sync_item(db, item, result, TicketStatus.PENDING_APPROVAL)
            return _payload(item, result)
        # This pause is the billing refund gate, so a blank label is BILLING.
        if not result.get("ticket_type"):
            result = {**result, "ticket_type": "BILLING"}
        item = _sync_item(db, item, result, TicketStatus.PENDING_APPROVAL)
        return _payload(item, result)

    ticket_type = _text(result.get("ticket_type"), 50)
    if not ticket_type:
        # A finished graph with no label is a model failure, not an open ticket.
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Graph did not return ticket_type",
        )

    item = _sync_item(
        db,
        item,
        result,
        TicketStatus.RESOLVED if result.get("action_ok") else TicketStatus.OPEN,
    )
    _index_resolved(item)
    return _payload(item, result)


def process_ticket_text(
    db: Session,
    ticket_text: str,
    email: str | None = None,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Insert the ticket, run the graph, and store the outcome."""
    # The row check requires exactly one owner. Reject the other shapes here.
    if (company_id is None) == (user_id is None):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket must belong to one company or one user",
        )
    item = crud.create_item(
        db,
        ticket_text=ticket_text,
        ticket_type="PENDING",
        status=TicketStatus.PROCESSING,
        company_id=company_id,
        user_id=user_id,
    )
    # thread_id is the row id so approve-refund can resume this checkpoint.
    config = {"configurable": {"thread_id": str(item.id)}}
    result = _invoke(
        db,
        {
            "ticket_text": ticket_text,
            "ticket_id": item.id,
            "email": (email or "").strip(),
            "company_id": company_id,
            "user_id": user_id,
        },
        config,
    )
    return _finish(db, item, result)


def _owned_item(
    db: Session,
    ticket_id: int,
    company_id: int | None,
    user_id: int | None,
) -> Item:
    """Load one ticket for the tenant the caller already named."""
    if company_id is not None and user_id is None:
        item = crud.get_item_for_company(db, ticket_id, company_id)
    elif user_id is not None and company_id is None:
        item = crud.get_item_for_user(db, ticket_id, user_id)
    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tenant")
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return item


def _pending_interrupt(config: dict):
    """Value stored on the current pause, or None when the thread is not waiting."""
    snapshot = graph.get_state(config)
    pending = snapshot.interrupts
    if not pending:
        return None
    return getattr(pending[0], "value", None)


def approve_or_reject_password_reset(
    db: Session,
    ticket_id: int,
    approved: bool,
    identity_verified: bool = False,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Resume a password-reset pause. The email is sent only after a verified approval."""
    item = _owned_item(db, ticket_id, company_id, user_id)
    if item.status != TicketStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not awaiting password reset approval",
        )
    config = {"configurable": {"thread_id": str(ticket_id)}}
    value = _pending_interrupt(config)
    if not isinstance(value, dict) or value.get("type") != "password_reset_approval":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not awaiting password reset approval",
        )
    if approved and not identity_verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Staff must confirm they verified the customer's identity",
        )
    expired = approval_expired(str(value.get("requested_at") or ""))
    resume_value = {
        "approved": False if expired else approved,
        "identity_verified": False if expired else identity_verified,
        "expired": expired,
    }
    result = _invoke(db, Command(resume=resume_value), config)
    return _finish(db, item, result)


def provide_password_answers(
    db: Session,
    ticket_id: int,
    answers: str,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Resume the identity questions on the same thread."""
    item = _owned_item(db, ticket_id, company_id, user_id)
    config = {"configurable": {"thread_id": str(ticket_id)}}
    value = _pending_interrupt(config)
    if not isinstance(value, dict) or value.get("type") != "password_verification":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not waiting for identity answers",
        )
    result = _invoke(db, Command(resume={"answers": answers}), config)
    return _finish(db, item, result)


def approve_or_reject_refund(
    db: Session,
    ticket_id: int,
    approved: bool,
    amount_update: float | None = None,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Resume a paused refund, or finish it when the checkpoint is gone."""
    item = _owned_item(db, ticket_id, company_id, user_id)
    if item.status != TicketStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not awaiting refund approval",
        )

    config = {"configurable": {"thread_id": str(ticket_id)}}
    snapshot = graph.get_state(config)
    pending_value = _pending_interrupt(config)
    if isinstance(pending_value, dict) and pending_value.get("type") == "password_reset_approval":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is awaiting password reset approval",
        )
    if snapshot.next:
        # Still waiting inside refund_approval.
        resume_value = {"approved": approved}
        if amount_update is not None:
            resume_value["amount"] = amount_update
        result = _invoke(db, Command(resume=resume_value), config)
    elif approved:
        # Checkpoint is gone; post the refund without the graph.
        if amount_update is not None:
            amount = amount_update
        else:
            amount = extract_amount(item.ticket_text)
        tool_result = post_refund(ticket_id, amount)
        result = {
            "ticket_text": item.ticket_text,
            "ticket_type": item.ticket_type or "BILLING",
            "action_taken": "post refund",
            "action_ok": True,
            "tool_result": tool_result,
            "messages": [
                AIMessage(
                    content=(
                        f"Tool call post_refund(ticket_id={ticket_id}, amount={amount}) "
                        f"-> {tool_result}"
                    )
                )
            ],
        }
    else:
        # New thread so a rejection cannot resume the old billing interrupt.
        result = _invoke(
            db,
            {
                "ticket_text": item.ticket_text,
                "ticket_id": item.id,
                "email": item.email or "",
                "company_id": item.company_id,
                "user_id": item.user_id,
                "skip_billing": True,
                "refund_approved": False,
            },
            {"configurable": {"thread_id": f"{ticket_id}-reject"}},
        )

    return _finish(db, item, result)


def provide_ticket_email(
    db: Session,
    ticket_id: int,
    email: str,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Resume the same thread with the caller's email."""
    item = _owned_item(db, ticket_id, company_id, user_id)
    config = {"configurable": {"thread_id": str(ticket_id)}}
    snapshot = graph.get_state(config)
    pending = snapshot.interrupts
    value = getattr(pending[0], "value", None) if pending else None
    if not isinstance(value, dict) or value.get("type") != "missing_data":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not waiting for an email",
        )
    result = _invoke(db, Command(resume={"email": email}), config)
    return _finish(db, item, result)
