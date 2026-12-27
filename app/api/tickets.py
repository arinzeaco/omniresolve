"""Personal ticket routes, plus company staff actions for refunds and repeats."""

import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_user, get_optional_user, limit_tickets
from app.models.user import User
from app.services.qdrant_service import mark_resolution_helpful
from app.services.ticket_processing import (
    approve_or_reject_password_reset,
    approve_or_reject_refund,
    process_ticket_text,
    provide_password_answers,
    provide_ticket_email,
)
from app.db.session import get_db

router = APIRouter(prefix="/tickets", tags=["tickets"])
logger = logging.getLogger(__name__)


class RefundApprovalRequest(BaseModel):
    """Body for POST /tickets/{id}/approve-refund."""

    approved: bool
    amount: float | None = None


class EmailReply(BaseModel):
    """Body for POST /tickets/{id}/email. api_key selects a company widget."""

    email: str
    api_key: str | None = None


class PasswordAnswers(BaseModel):
    """Body for POST /tickets/{id}/verify. api_key selects a company widget."""

    answers: str
    api_key: str | None = None


class PasswordResetApprovalRequest(BaseModel):
    """Body for POST /tickets/{id}/approve-password-reset."""

    approved: bool
    identity_verified: bool = False


def _require_personal(current_user: User) -> int:
    """Personal routes use the caller's user id. A company account is 403."""
    if current_user.company_id is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Personal account required",
        )
    return current_user.id


@router.post("/{ticket_id}/mark-repeat")
def mark_as_repeat(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Staff of this company mark the ticket as a repeat."""
    if current_user.company_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No company")
    item = crud.get_item_for_company(db, ticket_id, current_user.company_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    item.staff_confirmed_repeat = True
    db.commit()
    return {"status": "marked as repeat"}


@router.post("/{ticket_id}/mark-helpful")
def mark_as_helpful(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Staff mark a stored resolution helpful so its rating rises by 0.1."""
    if current_user.company_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No company")
    item = crud.get_item_for_company(db, ticket_id, current_user.company_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    try:
        rating = mark_resolution_helpful(ticket_id)
    except Exception:
        logger.exception("Could not raise the rating for ticket %s", ticket_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Knowledge base is unavailable",
        )
    if rating is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This resolution is not in the knowledge base",
        )
    return {"status": "marked helpful", "rating": rating}


@router.post(
    "/",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.ItemSubmitResponse,
    dependencies=[Depends(limit_tickets)],
)
def submit_ticket(
    item: schemas.ItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Personal intake. `limit_tickets` enforces the IP window before the graph runs."""
    user_id = _require_personal(current_user)
    return process_ticket_text(db, item.ticket_text, item.email, user_id=user_id)


@router.get("/", response_model=list[schemas.ItemResponse])
def list_tickets(
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """This person's tickets, newest first."""
    user_id = _require_personal(current_user)
    return crud.get_items_for_user(db, user_id, skip=skip, limit=limit)


@router.post("/{ticket_id}/email", response_model=schemas.ItemSubmitResponse)
def reply_with_email(
    ticket_id: int,
    body: EmailReply,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_user),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Resume a ticket that is waiting for an email.

    A personal account uses its user id. A company widget uses its api_key.
    """
    api_key = x_api_key or body.api_key
    if api_key:
        company = crud.get_company_by_api_key(db, api_key)
        if company is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid api_key",
            )
        item = crud.get_item_for_company(db, ticket_id, company.id)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
        return provide_ticket_email(db, ticket_id, body.email, company_id=company.id)
    if current_user is None or current_user.company_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tenant")
    item = crud.get_item_for_user(db, ticket_id, current_user.id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return provide_ticket_email(db, ticket_id, body.email, user_id=current_user.id)


@router.post("/{ticket_id}/verify", response_model=schemas.ItemSubmitResponse)
def reply_with_password_answers(
    ticket_id: int,
    body: PasswordAnswers,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_user),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Resume a password reset that is waiting for the customer's answers."""
    if not body.answers.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Answers are required")
    api_key = x_api_key or body.api_key
    if api_key:
        company = crud.get_company_by_api_key(db, api_key)
        if company is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid api_key")
        item = crud.get_item_for_company(db, ticket_id, company.id)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
        return provide_password_answers(db, ticket_id, body.answers, company_id=company.id)
    if current_user is None or current_user.company_id is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No tenant")
    item = crud.get_item_for_user(db, ticket_id, current_user.id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return provide_password_answers(db, ticket_id, body.answers, user_id=current_user.id)


@router.post("/{ticket_id}/approve-password-reset", response_model=schemas.ItemSubmitResponse)
def approve_password_reset(
    ticket_id: int,
    body: PasswordResetApprovalRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Staff gate for a password reset. Approval requires identity_verified."""
    if current_user.company_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No company")
    item = crud.get_item_for_company(db, ticket_id, current_user.company_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return approve_or_reject_password_reset(
        db,
        ticket_id,
        body.approved,
        body.identity_verified,
        company_id=current_user.company_id,
    )


@router.post("/{ticket_id}/approve-refund", response_model=schemas.ItemSubmitResponse)
def approve_refund(
        ticket_id: int,
        body: RefundApprovalRequest,
        db: Session = Depends(get_db),
        current_user: User = Depends(get_current_user)
):
    """Staff approval gate: post the refund or send the ticket back to diagnosis."""
    if current_user.company_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No company")
    item = crud.get_item_for_company(db, ticket_id, current_user.company_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return approve_or_reject_refund(
        db,
        ticket_id,
        body.approved,
        body.amount,
        company_id=current_user.company_id,
    )


@router.get("/{ticket_id}", response_model=schemas.ItemResponse)
def read_ticket(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """One ticket owned by this person. Missing ids are 404."""
    user_id = _require_personal(current_user)
    db_item = crud.get_item_for_user(db, ticket_id, user_id)
    if db_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return db_item
