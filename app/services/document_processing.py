"""Extract, chunk, and index one uploaded PDF. Runs after the upload response."""

import io

from app.db.session import SessionLocal
from app.models.document import Document
from app.services.document_faq import generate_faq_pairs
from app.services.document_index import index_document
from app.services.object_storage import get_bytes


def process_document(document_id: int) -> None:
    """Background entry. Opens its own session because the request session is closed."""
    db = SessionLocal()
    try:
        process_document_in_session(db, document_id)
    finally:
        db.close()


def process_document_in_session(db, document_id: int) -> None:
    """Read the PDF, index its text, and mark the row ready or failed."""
    document = db.query(Document).filter(Document.id == document_id).first()
    if document is None:
        return
    try:
        pages = extract_pdf_pages(get_bytes(document.r2_key))
        chunks = chunk_pages(pages)
        if not chunks:
            raise ValueError("No text found in the PDF")
        try:
            faqs = generate_faq_pairs(chunks)
        except Exception:
            faqs = []
        index_document(document, chunks, faqs)
        document.status = "ready"
        document.error = None
        db.commit()
    except Exception as exc:
        db.rollback()
        failed = db.query(Document).filter(Document.id == document_id).first()
        if failed is None:
            return
        failed.status = "failed"
        failed.error = str(exc)[:500]
        db.commit()


def extract_pdf_pages(data: bytes) -> list[tuple[int, str]]:
    """Text of each page, numbered from 1."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return [(index, page.extract_text() or "") for index, page in enumerate(reader.pages, start=1)]


def chunk_pages(pages: list[tuple[int, str]], size: int = 800, overlap: int = 100) -> list[dict]:
    """Split each page into overlapping pieces that keep that page number."""
    chunks = []
    step = max(1, size - overlap)
    for page, text in pages:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            continue
        start = 0
        while start < len(cleaned):
            chunks.append({"page": page, "text": cleaned[start : start + size]})
            if start + size >= len(cleaned):
                break
            start += step
    return chunks
