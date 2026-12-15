"""Public customer ticket intake and listing."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_user, limit_tickets
from app.models.user import User
from app.services.ticket_processing import (
    approve_or_reject_refund,
    process_ticket_text,
    provide_ticket_email,
)
from app.db.session import get_db

router = APIRouter(prefix="/tickets", tags=["tickets"])


class RefundApprovalRequest(BaseModel):
    """Body for POST /tickets/{id}/approve-refund."""

    approved: bool
    amount: float | None = None


class EmailReply(BaseModel):
    """Body for POST /tickets/{id}/email."""

    email: str

@router.post("/{ticket_id}/mark-repeat")
def mark_as_repeat(
        ticket_id: int,
        db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user),
):
    item = crud.get_item(db, ticket_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    item.staff_confirmed_repeat = True
    db.commit()
    return {"status": "marked as repeat"}


@router.post(
    "/",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.ItemSubmitResponse,
    dependencies=[Depends(limit_tickets)],
)
def submit_ticket(item: schemas.ItemCreate, db: Session = Depends(get_db)):
    """Public intake. `limit_tickets` enforces the IP window before the graph runs."""
    return process_ticket_text(db, item.ticket_text, item.email)


@router.get("/", response_model=list[schemas.ItemResponse])
def list_tickets(
        skip: int = Query(0, ge=0),
        limit: int = Query(10, ge=1, le=100),
        db: Session = Depends(get_db),
):
    """Public page of tickets, newest first."""
    return crud.get_items(db, skip=skip, limit=limit)


@router.post("/{ticket_id}/email", response_model=schemas.ItemSubmitResponse)
def reply_with_email(
        ticket_id: int,
        body: EmailReply,
        db: Session = Depends(get_db),
):
    """Resume the ticket thread with the caller's email address."""
    return provide_ticket_email(db, ticket_id, body.email)


@router.post("/{ticket_id}/approve-refund", response_model=schemas.ItemSubmitResponse)
def approve_refund(
        ticket_id: int,
        body: RefundApprovalRequest,
        db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Staff approval gate: post the refund or send the ticket back to diagnosis."""
    _ = current_user
    return approve_or_reject_refund(db, ticket_id, body.approved, body.amount)


@router.get("/{ticket_id}", response_model=schemas.ItemResponse)
def read_ticket(ticket_id: int, db: Session = Depends(get_db)):
    """Public read of one ticket. Missing ids are 404."""
    db_item = crud.get_item(db, ticket_id)
    if db_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return db_item
