"""Public chat widget. The company api_key chooses which tenant owns the ticket."""

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import limit_tickets
from app.db.session import get_db
from app.services.ticket_processing import process_ticket_text

router = APIRouter(tags=["chat"])


@router.post(
    "/chat",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.ItemSubmitResponse,
    dependencies=[Depends(limit_tickets)],
)
def chat(
    body: schemas.ChatRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Run the ticket graph for the company that owns this api_key."""
    company = crud.get_company_by_api_key(db, x_api_key or body.api_key or "")
    if company is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid api_key",
        )
    return process_ticket_text(db, body.message, body.email, company_id=company.id)
