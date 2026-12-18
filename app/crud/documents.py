"""Document metadata. Every read is scoped to one company or one user."""

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.document import Document


def list_documents(
    db: Session,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> list[Document]:
    """Newest documents for this owner."""
    return _owned_query(db, company_id, user_id).order_by(Document.id.desc()).all()


def list_widget_documents(
    db: Session,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> list[Document]:
    """Ready documents this owner has published to the widget."""
    return (
        _owned_query(db, company_id, user_id)
        .filter(Document.status == "ready", Document.widget_enabled.is_(True))
        .order_by(Document.id.desc())
        .all()
    )


def get_document_for_owner(
    db: Session,
    document_id: int,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> Document | None:
    """One document owned by this company or this user."""
    return _owned_query(db, company_id, user_id).filter(Document.id == document_id).first()


def next_version(
    db: Session,
    filename: str,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> int:
    """Next version number for this filename under this owner."""
    current = _owned_query(db, company_id, user_id).filter(Document.filename == filename)
    highest = current.with_entities(func.max(Document.version)).scalar()
    return int(highest or 0) + 1


def create_document(
    db: Session,
    *,
    filename: str,
    r2_key: str,
    version: int,
    company_id: int | None = None,
    user_id: int | None = None,
) -> Document:
    """Insert a processing row. The widget stays off until it is published."""
    document = Document(
        filename=filename,
        r2_key=r2_key,
        version=version,
        status="processing",
        widget_enabled=False,
        company_id=company_id,
        user_id=user_id,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def publish_document(db: Session, document: Document) -> Document:
    """Make this ready version live and take older copies of the same file offline."""
    if document.status != "ready":
        raise ValueError("Document is not ready")
    siblings = (
        _owned_query(db, document.company_id, document.user_id)
        .filter(Document.filename == document.filename)
        .all()
    )
    for sibling in siblings:
        sibling.widget_enabled = sibling.id == document.id
    db.commit()
    db.refresh(document)
    return document


def unpublish_document(db: Session, document: Document) -> Document:
    """Take this version off the widget. Other files are left as they are."""
    document.widget_enabled = False
    db.commit()
    db.refresh(document)
    return document


def _owned_query(db: Session, company_id: int | None, user_id: int | None):
    """Query for exactly one owner. Any other shape matches nothing."""
    query = db.query(Document)
    if company_id is not None and user_id is None:
        return query.filter(Document.company_id == company_id)
    if user_id is not None and company_id is None:
        return query.filter(Document.user_id == user_id)
    return query.filter(Document.id == -1)
