"""Public FAQ widget. Questions are answered from published PDFs and are not stored."""

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import limit_tickets
from app.db.session import get_db
from app.services.widget_answer import answer_question

router = APIRouter(tags=["widget"])


@router.post(
    "/widget/chat",
    response_model=schemas.WidgetChatResponse,
    dependencies=[Depends(limit_tickets)],
)
def widget_chat(
    body: schemas.WidgetChatRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Answer from the account's published documents. Nothing is written."""
    company_id, user_id = crud.owner_for_widget_key(db, x_api_key or body.api_key or "")
    if company_id is None and user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid api_key")
    return schemas.WidgetChatResponse(
        **answer_question(db, body.message, company_id=company_id, user_id=user_id)
    )
