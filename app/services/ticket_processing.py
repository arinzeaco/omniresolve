"""Run the ticket graph and persist an item."""

from fastapi import HTTPException, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from agent.graph import graph
from agent.state import ACTION_MAX_LENGTH
from app import crud


def _text(value: object, max_length: int) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    return text[:max_length] if text else None


def graph_response(result: dict) -> dict:
    payload = dict(result)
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
    return jsonable_encoder(payload)


def process_ticket_text(db: Session, ticket_text: str) -> dict:
    result = graph.invoke({"ticket_text": ticket_text})
    ticket_type = _text(result.get("ticket_type"), 50)
    if not ticket_type:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Graph did not return ticket_type",
        )

    messages = result.get("messages") or []
    last = messages[-1] if messages else None
    summary = getattr(last, "content", None) if last is not None else None

    item = crud.create_item(
        db,
        ticket_text=ticket_text,
        ticket_type=ticket_type,
        category=_text(result.get("category"), 100),
        diagnosis=_text(result.get("diagnosis"), 2000),
        action=_text(result.get("action_taken"), ACTION_MAX_LENGTH),
        summary=_text(summary, 2000),
        status="resolved" if result.get("action_ok") else "open",
    )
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
