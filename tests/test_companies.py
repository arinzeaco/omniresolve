"""Company registration, roles, and ticket isolation."""

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.companies import router as company_router
from app.core.security import create_access_token
from app.crud.companies import get_company_by_api_key, register_company
from app.crud.item import (
    create_item,
    get_item_for_company,
    get_item_for_user,
    get_items_for_company,
    get_items_for_user,
)
from app.db.base import Base
from app.db.session import get_db
from app.models.company import Company  # noqa: F401
from app.models.item import Item  # noqa: F401
from app.models.user import User  # noqa: F401


def test_register_company_and_hide_other_tenants():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        company_a, admin_a = register_company(db, "Acme", "a@acme.test", "password1")
        company_b, admin_b = register_company(db, "Beta", "b@beta.test", "password2")
        assert admin_a.company_id == company_a.id
        assert admin_a.role == "admin"
        assert admin_b.role == "admin"
        assert company_a.api_key != company_b.api_key
        assert get_company_by_api_key(db, company_a.api_key).id == company_a.id

        own = create_item(
            db,
            ticket_text="ours",
            ticket_type="PENDING",
            status="processing",
            company_id=company_a.id,
        )
        create_item(
            db,
            ticket_text="theirs",
            ticket_type="PENDING",
            status="processing",
            company_id=company_b.id,
        )
        visible = get_items_for_company(db, company_a.id)
        assert [item.id for item in visible] == [own.id]
        assert get_item_for_company(db, own.id, company_b.id) is None
        assert get_item_for_user(db, own.id, admin_a.id) is None
    finally:
        db.close()
        engine.dispose()


def test_admin_invites_staff_and_staff_cannot_manage_users():
    # One shared connection: TestClient calls the app from another thread.
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    db = session_factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        _other, outsider = register_company(db, "Beta", "b@beta.test", "password2")

        app = FastAPI()
        app.include_router(company_router)

        def _db():
            session = session_factory()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = _db
        client = TestClient(app)
        admin_headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}

        invited = client.post(
            "/companies/users",
            json={"email": "s@acme.test", "password": "password1"},
            headers=admin_headers,
        )
        assert invited.status_code == 201
        staff = invited.json()
        assert staff["role"] == "staff"
        assert staff["company_id"] == company.id

        staff_headers = {"Authorization": f"Bearer {create_access_token(str(staff['id']))}"}
        assert client.get("/companies/users", headers=staff_headers).status_code == 403
        assert client.post(
            "/companies/users",
            json={"email": "other@acme.test", "password": "password1"},
            headers=staff_headers,
        ).status_code == 403

        listed = client.get("/companies/users", headers=admin_headers)
        assert listed.status_code == 200
        assert {row["email"] for row in listed.json()} == {"a@acme.test", "s@acme.test"}
        assert client.patch(
            f"/companies/users/{outsider.id}",
            json={"is_active": False},
            headers=admin_headers,
        ).status_code == 404

        paused = client.patch(
            f"/companies/users/{staff['id']}",
            json={"is_active": False},
            headers=admin_headers,
        )
        assert paused.status_code == 200
        assert paused.json()["is_active"] is False
        assert client.patch(
            f"/companies/users/{admin.id}",
            json={"is_active": False},
            headers=admin_headers,
        ).status_code == 400
    finally:
        db.close()
        engine.dispose()


def test_ticket_belongs_to_one_company_or_one_user():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        person = User(
            email="person@example.com",
            hashed_password="x",
            is_active=True,
            role="user",
        )
        db.add(person)
        db.commit()
        db.refresh(person)

        company_ticket = create_item(
            db,
            ticket_text="company",
            ticket_type="PENDING",
            status="processing",
            company_id=company.id,
        )
        personal_ticket = create_item(
            db,
            ticket_text="personal",
            ticket_type="PENDING",
            status="processing",
            user_id=person.id,
        )
        assert get_items_for_company(db, company.id) == [company_ticket]
        assert get_items_for_user(db, person.id) == [personal_ticket]
        assert get_item_for_company(db, personal_ticket.id, company.id) is None
        assert get_item_for_user(db, company_ticket.id, person.id) is None
        assert get_item_for_user(db, personal_ticket.id, admin.id) is None

        with pytest.raises(IntegrityError):
            create_item(db, ticket_text="neither", ticket_type="PENDING", status="processing")
        db.rollback()
        with pytest.raises(IntegrityError):
            create_item(
                db,
                ticket_text="both",
                ticket_type="PENDING",
                status="processing",
                company_id=company.id,
                user_id=person.id,
            )
        db.rollback()
    finally:
        db.close()
        engine.dispose()
