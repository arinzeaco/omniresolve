"""PDF upload, scoped indexing, and the unsaved widget answer."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.documents import router as document_router
from app.api.widget import router as widget_router
from app.core.config import settings
from app.core.security import create_access_token, hash_password, hash_widget_key
from app.crud.companies import get_company_by_api_key, register_company
from app.crud.documents import create_document
from app.crud.users import invite_staff
from app.crud.widget_keys import owner_for_widget_key, regenerate_widget_key
from app.models.widget_key import WidgetKey
from app.db.base import Base
from app.db.session import get_db
from app.models.document import Document
from app.models.item import Item
from app.models.user import User
from app.services import qdrant_service as qs
from app.services.document_index import NOT_FOUND, choose_answer
from app.services.document_processing import process_document_in_session
from app.services.object_storage import put_bytes


def make_pdf(text: str) -> bytes:
    """One-page PDF whose extracted text is the given sentence."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 18 Tf 36 100 Td ({safe}) Tj ET\n".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
        ),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode()
        out += body
        out += b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


@pytest.fixture
def memory_qdrant():
    """Point document indexing at an in-memory Qdrant and hash embeddings."""
    previous = (qs._client, qs._force_hash, qs._vector_size)
    qs._client = QdrantClient(":memory:")
    qs._force_hash = True
    qs._vector_size = None
    try:
        yield qs._client
    finally:
        qs._client, qs._force_hash, qs._vector_size = previous


def test_choose_answer_prefers_a_strong_faq_then_an_excerpt():
    faq = {
        "kind": "faq",
        "document_id": 1,
        "page": 2,
        "text": "Five business days.",
        "question": "How long is a refund?",
        "answer": "Five business days.",
        "filename": "policy.pdf",
        "score": 0.9,
    }
    excerpt = {
        "kind": "chunk",
        "document_id": 1,
        "page": 2,
        "text": "Refunds take five business days.",
        "question": None,
        "answer": None,
        "filename": "policy.pdf",
        "score": 0.6,
    }
    names = {1: "policy.pdf"}
    chosen = choose_answer([excerpt, faq], names)
    assert chosen["source"] == "faq"
    assert chosen["answer"] == "Five business days."
    assert chosen["page"] == 2

    weak_faq = dict(faq, score=0.5)
    chosen = choose_answer([weak_faq, excerpt], names)
    assert chosen["source"] == "excerpt"
    assert chosen["page"] == 2
    assert "five business days" in chosen["answer"].lower()

    miss = choose_answer([dict(excerpt, score=0.1)], names)
    assert miss["answer"] == NOT_FOUND
    assert miss["source"] is None


def test_upload_lists_are_scoped_and_staff_cannot_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "r2_account_id", "")
    monkeypatch.setattr(settings, "r2_access_key_id", "")
    monkeypatch.setattr(settings, "r2_secret_access_key", "")
    monkeypatch.setattr(settings, "r2_bucket", "")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        other, _other_admin = register_company(db, "Beta", "b@beta.test", "password2")
        staff = invite_staff(db, company.id, "s@acme.test", "password1")
        person = User(
            email="p@example.com",
            hashed_password=hash_password("password1"),
            is_active=True,
            role="user",
        )
        db.add(person)
        db.commit()
        db.refresh(person)

        app = FastAPI()
        app.include_router(document_router)
        app.include_router(widget_router)

        def _db():
            session = factory()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _db
        client = TestClient(app)

        def headers(user):
            return {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

        with patch("app.api.documents.process_document") as job:
            uploaded = client.post(
                "/documents/upload",
                files={"file": ("policy.pdf", make_pdf("Refunds take five business days."), "application/pdf")},
                headers=headers(admin),
            )
        assert uploaded.status_code == 201
        body = uploaded.json()
        assert body["status"] == "processing"
        assert body["widget_enabled"] is False
        assert body["version"] == 1
        assert body["company_id"] == company.id
        assert body["user_id"] is None
        job.assert_called_once_with(body["id"])
        stored = list(tmp_path.rglob("*.pdf"))
        assert len(stored) == 1
        assert stored[0].read_bytes().startswith(b"%PDF")

        assert client.post(
            "/documents/upload",
            files={"file": ("note.pdf", make_pdf("Staff note."), "application/pdf")},
            headers=headers(staff),
        ).status_code == 403

        listed = client.get("/documents", headers=headers(staff))
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [body["id"]]
        assert client.get("/documents", headers=headers(_other_admin)).json() == []

        with patch("app.api.documents.process_document"):
            personal = client.post(
                "/documents/upload",
                files={"file": ("mine.pdf", make_pdf("Personal note."), "application/pdf")},
                headers=headers(person),
            )
        assert personal.status_code == 201
        assert personal.json()["user_id"] == person.id
        assert personal.json()["company_id"] is None
        assert [row["id"] for row in client.get("/documents", headers=headers(person)).json()] == [
            personal.json()["id"]
        ]
        assert body["id"] not in {row["id"] for row in client.get("/documents", headers=headers(person)).json()}
        created = client.post("/documents/widget-key", headers=headers(admin))
        assert created.status_code == 200
        widget_key = created.json()["api_key"]
        assert widget_key not in created.json()["prefix"] or len(created.json()["prefix"]) < len(widget_key)
        stored = db.query(WidgetKey).filter(WidgetKey.company_id == company.id).one()
        assert stored.key_hash == hash_widget_key(widget_key)
        assert widget_key != stored.key_hash
        assert widget_key not in stored.key_hash
        status_body = client.get("/documents/widget-key", headers=headers(admin)).json()
        assert status_body["prefix"] == widget_key[:8]
        assert "api_key" not in status_body
        assert widget_key not in str(status_body)
        assert client.post("/documents/widget-key", headers=headers(staff)).status_code == 403
        assert client.post(
            "/documents/upload",
            files={"file": ("note.pdf", make_pdf("Nope."), "application/pdf")},
            headers={"X-API-Key": widget_key},
        ).status_code == 401
        assert get_company_by_api_key(db, widget_key) is None
        assert owner_for_widget_key(db, company.api_key) == (None, None)
        assert other.id != company.id
    finally:
        db.close()
        engine.dispose()


def test_new_version_stays_offline_until_it_is_published(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "r2_account_id", "")
    monkeypatch.setattr(settings, "r2_access_key_id", "")
    monkeypatch.setattr(settings, "r2_secret_access_key", "")
    monkeypatch.setattr(settings, "r2_bucket", "")
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        _company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        app = FastAPI()
        app.include_router(document_router)

        def _db():
            session = factory()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _db
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        pdf = make_pdf("Refunds take five business days.")
        with patch("app.api.documents.process_document"):
            first = client.post(
                "/documents/upload",
                files={"file": ("policy.pdf", pdf, "application/pdf")},
                headers=headers,
            )
            second = client.post(
                "/documents/upload",
                files={"file": ("policy.pdf", pdf, "application/pdf")},
                headers=headers,
            )
        assert first.status_code == 201
        assert second.status_code == 201
        assert second.json()["version"] == 2
        assert client.post(f"/documents/{second.json()['id']}/publish", headers=headers).status_code == 400

        session = factory()
        for document_id in (first.json()["id"], second.json()["id"]):
            row = session.get(Document, document_id)
            row.status = "ready"
        session.commit()
        session.close()

        live = client.post(f"/documents/{first.json()['id']}/publish", headers=headers)
        assert live.status_code == 200
        assert live.json()["widget_enabled"] is True
        ready = client.post(f"/documents/{second.json()['id']}/publish", headers=headers)
        assert ready.status_code == 200
        assert ready.json()["widget_enabled"] is True
        listed = {row["id"]: row["widget_enabled"] for row in client.get("/documents", headers=headers).json()}
        assert listed[first.json()["id"]] is False
        assert listed[second.json()["id"]] is True
    finally:
        db.close()
        engine.dispose()


def test_processing_indexes_pages_and_optional_faq(tmp_path, monkeypatch, memory_qdrant):
    monkeypatch.setattr(settings, "document_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "r2_account_id", "")
    monkeypatch.setattr(settings, "r2_access_key_id", "")
    monkeypatch.setattr(settings, "r2_secret_access_key", "")
    monkeypatch.setattr(settings, "r2_bucket", "")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        company, _admin = register_company(db, "Acme", "a@acme.test", "password1")
        key = "documents/c1/policy.pdf"
        put_bytes(key, make_pdf("Refunds take five business days."))
        document = create_document(
            db,
            filename="policy.pdf",
            r2_key=key,
            version=1,
            company_id=company.id,
        )
        with patch(
            "app.services.document_processing.generate_faq_pairs",
            return_value=[
                {
                    "question": "How long do refunds take?",
                    "answer": "Five business days.",
                    "page": 1,
                }
            ],
        ):
            process_document_in_session(db, document.id)
        db.refresh(document)
        assert document.status == "ready"
        assert document.error is None
        from app.services.document_index import search_documents

        hits = search_documents(
            "How long do refunds take?",
            [document.id],
            company_id=company.id,
        )
        kinds = {hit["kind"] for hit in hits}
        assert "chunk" in kinds
        assert "faq" in kinds
        assert all(hit["page"] == 1 for hit in hits)
    finally:
        db.close()
        engine.dispose()


def test_unreadable_pdf_is_marked_failed(tmp_path, monkeypatch, memory_qdrant):
    monkeypatch.setattr(settings, "document_storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "r2_account_id", "")
    monkeypatch.setattr(settings, "r2_access_key_id", "")
    monkeypatch.setattr(settings, "r2_secret_access_key", "")
    monkeypatch.setattr(settings, "r2_bucket", "")
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        company, _admin = register_company(db, "Acme", "a@acme.test", "password1")
        put_bytes("documents/c1/bad.pdf", b"not a pdf")
        document = create_document(
            db,
            filename="bad.pdf",
            r2_key="documents/c1/bad.pdf",
            version=1,
            company_id=company.id,
        )
        process_document_in_session(db, document.id)
        db.refresh(document)
        assert document.status == "failed"
        assert document.error
        assert document.widget_enabled is False
    finally:
        db.close()
        engine.dispose()


def test_search_does_not_cross_owners(memory_qdrant):
    from app.services.document_index import index_document, search_documents

    company_doc = Document(
        id=1,
        company_id=10,
        user_id=None,
        filename="policy.pdf",
        r2_key="a",
        status="ready",
        widget_enabled=True,
        version=1,
    )
    other_doc = Document(
        id=2,
        company_id=20,
        user_id=None,
        filename="policy.pdf",
        r2_key="b",
        status="ready",
        widget_enabled=True,
        version=1,
    )
    text = "Refunds take five business days."
    index_document(company_doc, [{"page": 1, "text": text}], [])
    index_document(other_doc, [{"page": 1, "text": text}], [])
    own = search_documents(text, [1], company_id=10)
    foreign = search_documents(text, [1], company_id=20)
    assert own and own[0]["document_id"] == 1
    assert foreign == []


def test_widget_answers_without_saving_or_calling_a_chat_model(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_storage_dir", str(tmp_path))
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    db = factory()
    try:
        company, _admin = register_company(db, "Acme", "a@acme.test", "password1")
        other, _other_admin = register_company(db, "Beta", "b@beta.test", "password2")
        document = create_document(
            db,
            filename="policy.pdf",
            r2_key="documents/c/policy.pdf",
            version=1,
            company_id=company.id,
        )
        document.status = "ready"
        document.widget_enabled = True
        db.commit()
        person = User(
            email="p@example.com",
            hashed_password=hash_password("password1"),
            is_active=True,
            role="user",
        )
        db.add(person)
        db.commit()
        db.refresh(person)
        widget_key, _row = regenerate_widget_key(db, company_id=company.id)
        other_key, _other_row = regenerate_widget_key(db, company_id=other.id)
        personal_key, _personal_row = regenerate_widget_key(db, user_id=person.id)

        app = FastAPI()
        app.include_router(widget_router)

        def _db():
            session = factory()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _db
        client = TestClient(app)
        hit = {
            "kind": "faq",
            "document_id": document.id,
            "page": 1,
            "text": "Five business days.",
            "question": "How long do refunds take?",
            "answer": "Five business days.",
            "filename": "policy.pdf",
            "score": 0.91,
        }

        def fake_search(query, document_ids, company_id=None, user_id=None, top_k=5):
            assert document_ids == [document.id]
            assert company_id == company.id
            assert user_id is None
            return [hit]

        with patch("app.services.widget_answer.search_documents", side_effect=fake_search):
            with patch("langchain_ollama.ChatOllama.invoke", side_effect=AssertionError("llm")):
                answer = client.post(
                    "/widget/chat",
                    json={"message": "How long do refunds take?", "api_key": widget_key},
                )
        assert answer.status_code == 200
        assert answer.json()["source"] == "faq"
        assert answer.json()["answer"] == "Five business days."
        assert answer.json()["page"] == 1
        missed = client.post(
            "/widget/chat",
            json={"message": "How long do refunds take?", "api_key": other_key},
        )
        assert missed.status_code == 200
        assert missed.json()["answer"] == NOT_FOUND
        assert client.post(
            "/widget/chat",
            json={"message": "Hello", "api_key": company.api_key},
        ).status_code == 401
        assert client.post("/widget/chat", json={"message": "Hello", "api_key": "nope"}).status_code == 401
        replaced, _replaced_row = regenerate_widget_key(db, company_id=company.id)
        assert replaced != widget_key
        assert client.post(
            "/widget/chat",
            json={"message": "How long do refunds take?", "api_key": widget_key},
        ).status_code == 401
        personal = create_document(
            db,
            filename="mine.pdf",
            r2_key="documents/u/mine.pdf",
            version=1,
            user_id=person.id,
        )
        personal.status = "ready"
        personal.widget_enabled = True
        db.commit()

        def personal_search(query, document_ids, company_id=None, user_id=None, top_k=5):
            assert document_ids == [personal.id]
            assert company_id is None
            assert user_id == person.id
            return [dict(hit, kind="chunk", document_id=personal.id, score=0.6, answer=None)]

        with patch("app.services.widget_answer.search_documents", side_effect=personal_search):
            reply = client.post(
                "/widget/chat",
                json={"message": "What does my file say?", "api_key": personal_key},
            )
        assert reply.status_code == 200
        assert reply.json()["source"] == "excerpt"
        assert reply.json()["document_id"] == personal.id
        assert db.query(Item).count() == 0
    finally:
        db.close()
        engine.dispose()
