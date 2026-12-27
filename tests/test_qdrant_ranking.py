"""Stored ratings change which past resolutions search_similar returns."""

import pytest
from qdrant_client import QdrantClient

from app.services import qdrant_service as qs


@pytest.fixture
def memory_qdrant():
    """In-memory Qdrant with hash vectors, restored after the test."""
    previous = (qs._client, qs._force_hash, qs._vector_size)
    qs._client = QdrantClient(":memory:")
    qs._force_hash = True
    qs._vector_size = None
    qs.ensure_collection()
    try:
        yield qs
    finally:
        qs._client, qs._force_hash, qs._vector_size = previous


def test_higher_rating_ranks_above_an_equal_cosine_match(memory_qdrant):
    """Same text, so cosine matches. The higher stored rating comes first."""
    text = "cannot log in to my account"
    memory_qdrant.upsert_ticket(1, text, "Asked again", rating=0.4)
    memory_qdrant.upsert_ticket(2, text, "Sent a reset", rating=1.0)
    hits = memory_qdrant.search_similar(text, top_k=3)
    assert [hit["ticket_id"] for hit in hits] == [2, 1]
    assert hits[0]["score"] == pytest.approx(hits[1]["score"])
    assert hits[0]["rating"] > hits[1]["rating"]
    assert hits[0]["final_score"] > hits[1]["final_score"]
    assert hits[0]["final_score"] == pytest.approx(
        0.7 * hits[0]["score"] + 0.3 * hits[0]["rating"]
    )


def test_rating_below_threshold_is_excluded_when_a_better_hit_exists(memory_qdrant):
    """A rating under 0.3 drops out while any stronger point was retrieved."""
    text = "cannot log in to my account"
    memory_qdrant.upsert_ticket(1, text, "Sent a reset", rating=1.0)
    memory_qdrant.upsert_ticket(2, text, "Old weak fix", rating=0.2)
    hits = memory_qdrant.search_similar(text, top_k=3)
    assert [hit["ticket_id"] for hit in hits] == [1]
    assert all(hit["rating"] >= 0.3 for hit in hits)


def test_weak_rating_is_returned_when_it_is_the_only_hit(memory_qdrant):
    """A rating under 0.3 stays when nothing stronger was retrieved."""
    memory_qdrant.upsert_ticket(4, "printer jam on floor 2", "Replaced the tray", rating=0.2)
    hits = memory_qdrant.search_similar("printer jam on floor 2", top_k=3)
    assert [hit["ticket_id"] for hit in hits] == [4]
    assert hits[0]["rating"] == pytest.approx(0.2)


def test_mark_resolution_helpful_raises_rating_and_caps_at_one(memory_qdrant):
    """A helpful mark adds 0.1. A rating already at the top stays at 1.0."""
    text = "cannot log in to my account"
    memory_qdrant.upsert_ticket(1, text, "Asked again", rating=0.4)
    memory_qdrant.upsert_ticket(2, text, "Sent a reset", rating=1.0)
    assert memory_qdrant.mark_resolution_helpful(1) == pytest.approx(0.5)
    assert memory_qdrant.mark_resolution_helpful(2) == pytest.approx(1.0)
    assert memory_qdrant.mark_resolution_helpful(99) is None
    stored = memory_qdrant.get_client().retrieve(
        collection_name=qs.settings.qdrant_collection,
        ids=[1, 2],
        with_payload=True,
    )
    ratings = {point.id: point.payload["rating"] for point in stored}
    assert ratings[1] == pytest.approx(0.5)
    assert ratings[2] == pytest.approx(1.0)


def test_upsert_writes_csat_score_onto_the_point(memory_qdrant):
    """The Postgres CSAT value is stored on the Qdrant payload."""
    memory_qdrant.upsert_ticket(
        7,
        "charged twice",
        "Posted a refund",
        rating=1.0,
        csat_score=4,
    )
    stored = memory_qdrant.get_client().retrieve(
        collection_name=qs.settings.qdrant_collection,
        ids=[7],
        with_payload=True,
    )
    assert stored[0].payload["csat_score"] == 4
