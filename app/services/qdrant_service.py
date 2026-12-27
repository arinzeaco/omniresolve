"""Qdrant vector store for resolved tickets."""

from __future__ import annotations

import hashlib
import logging
import math

from qdrant_client import QdrantClient
from qdrant_client.http.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)

from app.core.config import settings

logger = logging.getLogger(__name__)

DEFAULT_VECTOR_SIZE = 384
# final_score = cosine weight * similarity + rating weight * stored rating.
_COSINE_WEIGHT = 0.7
_RATING_WEIGHT = 0.3
# A weak resolution stays out of the result when any stronger one was retrieved.
_MIN_RATING = 0.3
_HELPFUL_STEP = 0.1
_RATING_CAP = 1.0
# Read past the cosine top_k so a higher rating can replace a weak neighbor.
_RANK_POOL = 20

_client: QdrantClient | None = None
_embedder = None
_vector_size: int | None = None
_force_hash = False


def get_client() -> QdrantClient:
    """Reuse one client. `:memory:` is in-process; remote clients skip the version check."""
    global _client
    if _client is None:
        url = (settings.qdrant_url or "").strip()
        if url in {":memory:", "memory", "inmemory"}:
            _client = QdrantClient(":memory:")
        else:
            # Mismatched client and server builds can still query.
            _client = QdrantClient(url=url, check_compatibility=False)
        ensure_collection(_client)
    return _client


def ensure_collection(client: QdrantClient | None = None) -> None:
    """Create the resolved-tickets collection if it does not exist."""
    client = client or get_client()
    name = settings.qdrant_collection
    if _collection_exists(client, name):
        return
    size = _embedding_size()
    client.create_collection(
        collection_name=name,
        vectors_config=VectorParams(size=size, distance=Distance.COSINE),
    )


def _collection_exists(client: QdrantClient, name: str) -> bool:
    """True when the collection is already there.

    `collection_exists` is the newer client method. Older builds only list.
    """
    exists = getattr(client, "collection_exists", None)
    if callable(exists):
        return bool(exists(name))
    collections = client.get_collections().collections
    return any(collection.name == name for collection in collections)


def _embedding_size() -> int:
    """Length of one real embedding, cached so the collection matches the model."""
    global _vector_size
    if _vector_size is None:
        _vector_size = len(embed_text("dimension probe"))
    return _vector_size


def embed_text(text: str) -> list[float]:
    """Embed ticket text. Prefers sentence-transformers, then OpenAI, then Ollama.

    A hash vector is the last resort. Tests can force it with `_force_hash`.
    """
    if not _force_hash:
        for factory in (_sentence_transformer_embed, _openai_embed, _ollama_embed):
            vector = factory(text)
            if vector is not None:
                return vector
    return _hash_embed(text, size=_vector_size or DEFAULT_VECTOR_SIZE)


def _sentence_transformer_embed(text: str) -> list[float] | None:
    """Local MiniLM embedding. None when torch or the model is missing."""
    global _embedder
    try:
        if _embedder is None:
            from sentence_transformers import SentenceTransformer

            _embedder = SentenceTransformer(settings.embedding_model)
        vector = _embedder.encode(text or "", normalize_embeddings=True)
        return vector.tolist()
    except Exception as exc:
        logger.debug("sentence-transformers unavailable: %s", exc)
        return None


def _openai_embed(text: str) -> list[float] | None:
    """OpenAI embedding at 384 dims. None when the key is missing or the call fails."""
    api_key = (settings.openai_api_key or "").strip()
    if not api_key:
        return None
    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key)
        response = client.embeddings.create(
            model=settings.openai_embedding_model,
            input=text or "",
            # 384 matches all-MiniLM-L6-v2 so one collection fits every backend.
            dimensions=DEFAULT_VECTOR_SIZE,
        )
        return list(response.data[0].embedding)
    except Exception as exc:
        logger.debug("OpenAI embeddings unavailable: %s", exc)
        return None


def _ollama_embed(text: str) -> list[float] | None:
    """Ollama embedding. None when the model is not reachable."""
    try:
        from langchain_ollama import OllamaEmbeddings

        embeddings = OllamaEmbeddings(model=settings.ollama_embed_model)
        return list(embeddings.embed_query(text or ""))
    except Exception as exc:
        logger.debug("Ollama embeddings unavailable: %s", exc)
        return None


def _hash_embed(text: str, size: int = DEFAULT_VECTOR_SIZE) -> list[float]:
    """Deterministic unit vector used when no embedding backend is installed."""
    digest = hashlib.sha256((text or "").encode("utf-8")).digest()
    raw = digest
    while len(raw) < size * 4:
        raw += hashlib.sha256(raw).digest()
    values = []
    for i in range(0, size * 4, 4):
        number = int.from_bytes(raw[i : i + 4], "little", signed=True) / 2**31
        values.append(number)
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


def _payload_float(payload: dict, key: str, default: float) -> float:
    """A payload number, or the default when the field is missing or not numeric."""
    try:
        value = payload.get(key, default)
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def upsert_ticket(
    ticket_id: int,
    ticket_text: str,
    resolution: str,
    rating: float = 1.0,
    reopen_count: int = 0,
    last_relapse: str | None = None,
    company_id: int | None = None,
    csat_score: int | None = None,
) -> None:
    """Embed a resolved ticket and upsert it into Qdrant."""
    client = get_client()
    ensure_collection(client)
    point = PointStruct(
        id=int(ticket_id),
        vector=embed_text(ticket_text),
        payload={
            "ticket_id": int(ticket_id),
            "ticket_text": ticket_text,
            "resolution": resolution,
            "rating": rating,
            "reopen_count": reopen_count,
            "last_relapse": last_relapse,
            "company_id": company_id,
            "csat_score": csat_score,
        },
    )
    client.upsert(collection_name=settings.qdrant_collection, points=[point])


def search_similar(
    ticket_text: str,
    top_k: int = 3,
    exclude_ticket_id: int | None = None,
    company_id: int | None = None,
) -> list[dict]:
    """Return similar resolutions re-ranked by cosine similarity and stored rating.

    `score` stays the cosine similarity. `final_score` is 0.7 * score + 0.3 * rating.
    A rating below 0.3 is left out when any other hit is strong enough.
    """
    client = get_client()
    ensure_collection(client)
    vector = embed_text(ticket_text)
    query_filter = None
    if company_id is not None:
        # Same company filter. Ranking happens after the cosine query.
        query_filter = Filter(
            must=[
                FieldCondition(
                    key="company_id",
                    match=MatchValue(value=int(company_id)),
                )
            ]
        )
    pool = max(top_k, _RANK_POOL)
    response = client.query_points(
        collection_name=settings.qdrant_collection,
        query=vector,
        query_filter=query_filter,
        # One extra slot so dropping the current ticket still fills the pool.
        limit=pool + (1 if exclude_ticket_id is not None else 0),
        with_payload=True,
    )
    hits = getattr(response, "points", response) or []
    ranked: list[dict] = []
    for hit in hits:
        payload = hit.payload or {}
        ticket_id = payload.get("ticket_id")
        if exclude_ticket_id is not None and ticket_id == exclude_ticket_id:
            continue
        cosine = _payload_float({"score": getattr(hit, "score", None)}, "score", 0.0)
        rating = _payload_float(payload, "rating", 1.0)
        ranked.append(
            {
                "ticket_id": ticket_id,
                "ticket_text": payload.get("ticket_text", ""),
                "resolution": payload.get("resolution", ""),
                "score": cosine,
                "rating": rating,
                "final_score": _COSINE_WEIGHT * cosine + _RATING_WEIGHT * rating,
                "reopen_count": payload.get("reopen_count", 0),
                "last_relapse": payload.get("last_relapse", None),
                "csat_score": payload.get("csat_score"),
            }
        )
    eligible = [item for item in ranked if item["rating"] >= _MIN_RATING]
    # Keep a weak hit only when every retrieved point is below the threshold.
    chosen = eligible if eligible else ranked
    chosen.sort(key=lambda item: item["final_score"], reverse=True)
    return chosen[:top_k]


def mark_resolution_helpful(ticket_id: int) -> float | None:
    """Raise one stored rating by 0.1, capped at 1.0. None when the point is absent."""
    client = get_client()
    found = client.retrieve(
        collection_name=settings.qdrant_collection,
        ids=[int(ticket_id)],
        with_payload=True,
    )
    if not found:
        return None
    payload = found[0].payload or {}
    rating = min(_RATING_CAP, _payload_float(payload, "rating", 1.0) + _HELPFUL_STEP)
    client.set_payload(
        collection_name=settings.qdrant_collection,
        payload={"rating": rating},
        points=[int(ticket_id)],
    )
    return rating


def update_ticket_score(ticket_id: int, rating: float, reopen_count: int, last_relapse: str | None) -> None:
    """Update the success fields on an existing Qdrant point."""
    from datetime import datetime

    client = get_client()
    client.set_payload(
        collection_name=settings.qdrant_collection,
        payload={
            "rating": rating,
            "reopen_count": reopen_count,
            "last_relapse": last_relapse or datetime.utcnow().isoformat(),
        },
        points=[ticket_id],
    )
