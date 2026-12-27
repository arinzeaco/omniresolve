"""Personal registration stays off the company tenant."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.auth import router as auth_router
from app.db.base import Base
from app.db.session import get_db
from app.models.company import Company  # noqa: F401
from app.models.user import User  # noqa: F401
from app.services.document_prompt import INSTRUCTION, build_document_prompt


def test_document_prompt_keeps_the_question_and_excerpt():
    prompt = build_document_prompt("Who is Ada?", "Ada builds support tools.")
    assert INSTRUCTION in prompt
    assert "Question: Who is Ada?" in prompt
    assert "Ada builds support tools." in prompt


def test_register_personal_account_then_reject_a_duplicate():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(auth_router)

    def _db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = _db
    client = TestClient(app)
    created = client.post(
        "/auth/register",
        json={"email": "Ada@Example.com", "password": "password1"},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["role"] == "user"
    assert body["company_id"] is None
    assert body["api_key"] is None
    assert body["access_token"]

    me = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["email"] == "ada@example.com"
    assert me.json()["company_id"] is None
    assert me.json()["role"] == "user"

    duplicate = client.post(
        "/auth/register",
        json={"email": "ada@example.com", "password": "password1"},
    )
    assert duplicate.status_code == 400
    engine.dispose()
