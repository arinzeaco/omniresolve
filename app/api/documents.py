"""Authenticated PDF upload and publish. Staff see only their company's files."""

import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_user
from app.db.session import get_db
from app.models.user import User
from app.services.document_processing import process_document
from app.services.object_storage import delete_bytes, put_bytes

router = APIRouter(prefix="/documents", tags=["documents"])

MAX_PDF_BYTES = 15 * 1024 * 1024


def _scope(user: User) -> tuple[int | None, int | None]:
    """Company accounts own company files. A personal account owns its own."""
    if user.company_id is not None:
        return user.company_id, None
    return None, user.id


def _can_upload(user: User) -> bool:
    """Company upload is admin-only. A personal account uploads its own files."""
    if user.company_id is None:
        return True
    return user.role == "admin"


def _can_manage_widget_key(user: User) -> bool:
    """The company admin or the personal account owns the widget key."""
    return _can_upload(user)


@router.post("/upload", status_code=status.HTTP_201_CREATED, response_model=schemas.DocumentResponse)
def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Save a PDF and start indexing. The widget stays off until publish."""
    if not _can_upload(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin only")
    filename = Path(file.filename or "document.pdf").name
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="PDF required")
    data = file.file.read(MAX_PDF_BYTES + 1)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="PDF is too large")
    company_id, user_id = _scope(current_user)
    version = crud.next_version(db, filename, company_id=company_id, user_id=user_id)
    owner = f"c{company_id}" if company_id is not None else f"u{user_id}"
    key = f"documents/{owner}/{uuid.uuid4().hex}.pdf"
    put_bytes(key, data)
    try:
        document = crud.create_document(
            db,
            filename=filename,
            r2_key=key,
            version=version,
            company_id=company_id,
            user_id=user_id,
        )
    except Exception:
        delete_bytes(key)
        raise
    background_tasks.add_task(process_document, document.id)
    return document


@router.post("/widget-key", response_model=schemas.WidgetKeyCreated)
def regenerate_widget_key(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create or replace the widget key. The plain key is in this response only."""
    if not _can_manage_widget_key(current_user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin only")
    company_id, user_id = _scope(current_user)
    plain, row = crud.regenerate_widget_key(db, company_id=company_id, user_id=user_id)
    return schemas.WidgetKeyCreated(api_key=plain, prefix=row.key_prefix)


@router.get("/widget-key", response_model=schemas.WidgetKeyStatus)
def read_widget_key(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Prefix of the active widget key. The full key is not stored."""
    company_id, user_id = _scope(current_user)
    row = crud.get_widget_key_for_owner(db, company_id=company_id, user_id=user_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Widget key has not been created")
    return schemas.WidgetKeyStatus(prefix=row.key_prefix, created_at=row.created_at)


@router.get("", response_model=list[schemas.DocumentResponse])
def list_documents(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Documents for the caller's company, or for the personal account."""
    company_id, user_id = _scope(current_user)
    return crud.list_documents(db, company_id=company_id, user_id=user_id)


@router.post("/{document_id}/publish", response_model=schemas.DocumentResponse)
def publish_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Make a ready version live. The previous version of that file goes offline."""
    company_id, user_id = _scope(current_user)
    document = crud.get_document_for_owner(
        db, document_id, company_id=company_id, user_id=user_id
    )
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    try:
        return crud.publish_document(db, document)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{document_id}/unpublish", response_model=schemas.DocumentResponse)
def unpublish_document(
    document_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Take this version off the widget."""
    company_id, user_id = _scope(current_user)
    document = crud.get_document_for_owner(
        db, document_id, company_id=company_id, user_id=user_id
    )
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return crud.unpublish_document(db, document)
