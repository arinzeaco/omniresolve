"""Run the ticket graph and persist an item."""

from fastapi import HTTPException, status
from fastapi.encoders import jsonable_encoder
from langchain_core.messages import AIMessage
from langgraph.types import Command
from sqlalchemy.orm import Session

from agent.graph import graph
from agent.nodes import extract_amount, post_refund
from agent.state import ACTION_MAX_LENGTH
from app import crud
from app.models.item import Item
from app.services.qdrant_service import upsert_ticket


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


def _sync_item(db: Session, item: Item, result: dict, ticket_status: str) -> Item:
    """Copy the graph fields the items row stores, set status, and commit."""
    ticket_type = _text(result.get("ticket_type"), 50)
    if ticket_type:
        item.ticket_type = ticket_type
    item.category = _text(result.get("category"), 100)
    item.diagnosis = _text(result.get("diagnosis"), 2000)
    item.action = _text(result.get("action_taken"), ACTION_MAX_LENGTH)
    messages = result.get("messages") or []
    last = messages[-1] if messages else None
    item.summary = _text(_message_content(last), 2000)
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
    if (item.status or "").lower() != "resolved":
        return
    try:
        upsert_ticket(item.id, item.ticket_text, _resolution_text(item))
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
            "status": item.status,
            "timestamp": item.timestamp,
        }
    )
    return jsonable_encoder(payload)


def process_ticket_text(db: Session, ticket_text: str) -> dict:
    """Insert the ticket, run the graph, and store the outcome."""
    item = crud.create_item(
        db,
        ticket_text=ticket_text,
        ticket_type="PENDING",
        status="processing",
    )
    # thread_id is the row id so approve-refund can resume this checkpoint.
    config = {"configurable": {"thread_id": str(item.id)}}
    result = graph.invoke(
        {"ticket_text": ticket_text, "ticket_id": item.id},
        config,
    )

    if _is_interrupted(result):
        # This pause is the billing refund gate, so a blank label is BILLING.
        if not result.get("ticket_type"):
            result = {**result, "ticket_type": "BILLING"}
        item = _sync_item(db, item, result, "pending_approval")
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
        "resolved" if result.get("action_ok") else "open",
    )
    _index_resolved(item)
    return _payload(item, result)


def approve_or_reject_refund(db: Session, ticket_id: int, approved: bool) -> dict:
    """Resume a paused refund, or finish it when the checkpoint is gone."""
    item = crud.get_item(db, ticket_id)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )
    if (item.status or "").lower() != "pending_approval":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ticket is not awaiting refund approval",
        )

    config = {"configurable": {"thread_id": str(ticket_id)}}
    snapshot = graph.get_state(config)
    if snapshot.next:
        # Still waiting inside refund_approval.
        result = graph.invoke(Command(resume={"approved": approved}), config)
    elif approved:
        # MemorySaver died with the process; post the refund without the graph.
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
        result = graph.invoke(
            {
                "ticket_text": item.ticket_text,
                "ticket_id": item.id,
                "skip_billing": True,
                "refund_approved": False,
            },
            {"configurable": {"thread_id": f"{ticket_id}-reject"}},
        )

    if _is_interrupted(result):
        item = _sync_item(db, item, result, "pending_approval")
        return _payload(item, result)

    item = _sync_item(
        db,
        item,
        result,
        "resolved" if result.get("action_ok") else "open",
    )
    _index_resolved(item)
    return _payload(item, result)
