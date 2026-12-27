"""Index PDF chunks and FAQ pairs in a Qdrant collection separate from tickets."""

from __future__ import annotations

import uuid

from qdrant_client.http.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PointStruct,
    VectorParams,
)

from app.core.config import settings
from app.models.document import Document
from app.services.qdrant_service import embed_text, get_client

NOT_FOUND = "I couldn't find an answer in the documents."


def ensure_documents_collection(client=None) -> None:
    """Create the document collection when it is missing."""
    from app.services.qdrant_service import _collection_exists, _embedding_size

    client = client or get_client()
    name = settings.qdrant_documents_collection
    if _collection_exists(client, name):
        return
    client.create_collection(
        collection_name=name,
        vectors_config=VectorParams(size=_embedding_size(), distance=Distance.COSINE),
    )


def index_document(document: Document, chunks: list[dict], faqs: list[dict]) -> None:
    """Replace this document's points with the new chunks and FAQ pairs."""
    client = get_client()
    ensure_documents_collection(client)
    _delete_document_points(client, document.id)
    points = [_chunk_point(document, chunk) for chunk in chunks]
    points.extend(_faq_point(document, faq) for faq in faqs)
    if points:
        client.upsert(collection_name=settings.qdrant_documents_collection, points=points)


def search_documents(
    query: str,
    document_ids: list[int],
    *,
    company_id: int | None = None,
    user_id: int | None = None,
    top_k: int = 5,
) -> list[dict]:
    """Nearest chunks and FAQ pairs inside this owner's enabled documents."""
    if not document_ids:
        return []
    if (company_id is None) == (user_id is None):
        return []
    client = get_client()
    ensure_documents_collection(client)
    owner_key = "company_id" if company_id is not None else "user_id"
    owner_value = company_id if company_id is not None else user_id
    query_filter = Filter(
        must=[
            FieldCondition(key="document_id", match=MatchAny(any=[int(item) for item in document_ids])),
            FieldCondition(key=owner_key, match=MatchValue(value=int(owner_value))),
        ]
    )
    response = client.query_points(
        collection_name=settings.qdrant_documents_collection,
        query=embed_text(query),
        query_filter=query_filter,
        limit=top_k,
        with_payload=True,
    )
    hits = getattr(response, "points", response) or []
    results = []
    for hit in hits:
        payload = hit.payload or {}
        results.append(
            {
                "kind": payload.get("kind"),
                "document_id": payload.get("document_id"),
                "page": payload.get("page"),
                "text": payload.get("text") or "",
                "question": payload.get("question"),
                "answer": payload.get("answer"),
                "filename": payload.get("filename") or "",
                "score": getattr(hit, "score", None) or 0.0,
            }
        )
    return results


def choose_answer(hits: list[dict], filenames: dict[int, str]) -> dict:
    """Pick a strong FAQ, otherwise an excerpt, otherwise the fixed miss."""
    ranked = sorted(hits, key=lambda hit: hit.get("score") or 0.0, reverse=True)
    for hit in ranked:
        if hit.get("kind") == "faq" and (hit.get("score") or 0.0) >= settings.faq_score_threshold:
            document_id = hit.get("document_id")
            return {
                "answer": hit.get("answer") or hit.get("text") or NOT_FOUND,
                "source": "faq",
                "page": hit.get("page"),
                "filename": filenames.get(document_id) or hit.get("filename"),
                "document_id": document_id,
            }
    for hit in ranked:
        if (hit.get("score") or 0.0) >= settings.excerpt_score_threshold and hit.get("text"):
            document_id = hit.get("document_id")
            return {
                "answer": hit["text"],
                "source": "excerpt",
                "page": hit.get("page"),
                "filename": filenames.get(document_id) or hit.get("filename"),
                "document_id": document_id,
            }
    return {
        "answer": NOT_FOUND,
        "source": None,
        "page": None,
        "filename": None,
        "document_id": None,
    }


def _delete_document_points(client, document_id: int) -> None:
    """Drop points from an earlier processing run of this document."""
    client.delete(
        collection_name=settings.qdrant_documents_collection,
        points_selector=Filter(
            must=[FieldCondition(key="document_id", match=MatchValue(value=int(document_id)))]
        ),
    )


def _chunk_point(document: Document, chunk: dict) -> PointStruct:
    return PointStruct(
        id=str(uuid.uuid4()),
        vector=embed_text(chunk["text"]),
        payload=_payload(document, "chunk", chunk["page"], chunk["text"]),
    )


def _faq_point(document: Document, faq: dict) -> PointStruct:
    # The visitor question is matched against the FAQ question, not the answer.
    return PointStruct(
        id=str(uuid.uuid4()),
        vector=embed_text(faq["question"]),
        payload=_payload(
            document,
            "faq",
            faq["page"],
            faq["answer"],
            question=faq["question"],
            answer=faq["answer"],
        ),
    )


def _payload(
    document: Document,
    kind: str,
    page: int,
    text: str,
    question: str | None = None,
    answer: str | None = None,
) -> dict:
    return {
        "kind": kind,
        "document_id": document.id,
        "company_id": document.company_id,
        "user_id": document.user_id,
        "page": page,
        "text": text,
        "question": question,
        "answer": answer,
        "filename": document.filename,
    }
