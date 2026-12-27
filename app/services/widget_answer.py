"""Answer a visitor question from published documents. No ticket is created."""

from sqlalchemy.orm import Session

from app.crud.documents import list_widget_documents
from app.services.document_index import NOT_FOUND, choose_answer, search_documents
from app.services.document_prompt import compose_excerpt_answer


def answer_question(
    db: Session,
    message: str,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> dict:
    """Search this owner's live documents and choose a FAQ, an excerpt, or a miss."""
    documents = list_widget_documents(db, company_id=company_id, user_id=user_id)
    if not documents:
        return {
            "answer": NOT_FOUND,
            "source": None,
            "page": None,
            "filename": None,
            "document_id": None,
        }
    filenames = {document.id: document.filename for document in documents}
    try:
        hits = search_documents(
            message,
            list(filenames),
            company_id=company_id,
            user_id=user_id,
        )
    except Exception:
        # A down vector store still answers with the fixed miss. Nothing is saved.
        return {
            "answer": NOT_FOUND,
            "source": None,
            "page": None,
            "filename": None,
            "document_id": None,
        }
    chosen = choose_answer(hits, filenames)
    # FAQ hits are already an answer. Excerpts go through the document prompt.
    if chosen.get("source") == "excerpt" and chosen.get("answer"):
        composed = compose_excerpt_answer(message, chosen["answer"])
        if composed:
            chosen = {**chosen, "answer": composed}
    return chosen
