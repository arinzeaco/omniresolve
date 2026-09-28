"""Public customer ticket intake and listing."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import limit_tickets
from app.services.ticket_processing import process_ticket_text
from app.db.session import get_db

router = APIRouter(prefix="/tickets", tags=["tickets"])


@router.post(
    "/",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.ItemSubmitResponse,
    dependencies=[Depends(limit_tickets)],
)
def submit_ticket(item: schemas.ItemCreate, db: Session = Depends(get_db)):
    return process_ticket_text(db, item.ticket_text)


@router.get("/", response_model=list[schemas.ItemResponse])
def list_tickets(
    skip: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return crud.get_items(db, skip=skip, limit=limit)


@router.get("/{ticket_id}", response_model=schemas.ItemResponse)
def read_ticket(ticket_id: int, db: Session = Depends(get_db)):
    db_item = crud.get_item(db, ticket_id)
    if db_item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return db_item
