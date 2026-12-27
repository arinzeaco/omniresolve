"""Admin promotion and the emailed staff invite."""

import logging
import re
from datetime import datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.companies import router as company_router
from app.core.security import create_access_token
from app.crud.companies import register_company
from app.crud.users import authenticate_user, invite_staff
from app.db.base import Base
from app.db.session import get_db
from app.models.audit_event import AuditEvent
from app.models.staff_invite import StaffInvite
from app.models.user import User


def _token(payload: dict) -> str:
    match = re.search(r"/companies/invites/([^/\s]+)", payload["text"])
    assert match, payload["text"]
    return match.group(1)


def _client():
    """SQLite app with the company routes. Returns (client, session_factory, close)."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)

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

    def close():
        engine.dispose()

    return client, session_factory, close


def _capture_email(monkeypatch):
    sent = []

    def _send(payload):
        sent.append(payload)
        return {"id": "email_1"}

    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setattr("app.services.mail.resend.Emails.send", _send)
    return sent


def _invite(client, headers, email="s@acme.test"):
    response = client.post(
        "/companies/users/invite",
        json={"email": email},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["role"] == "staff"
    assert body["is_active"] is False
    assert body["activated_at"] is None
    return body


def test_admin_promotes_staff_and_records_who_and_when(caplog):
    client, session_factory, close = _client()
    db = session_factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        staff = invite_staff(db, company.id, "s@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        with caplog.at_level(logging.INFO, logger="app.crud.staff_invites"):
            promoted = client.post(
                f"/companies/users/{staff.id}/promote-admin",
                headers=headers,
            )
        assert promoted.status_code == 200
        assert promoted.json()["role"] == "admin"
        assert f"user {admin.id} promoted user {staff.id} to admin" in caplog.text

        check = session_factory()
        try:
            event = check.query(AuditEvent).one()
            assert event.action == "promote_admin"
            assert event.actor_id == admin.id
            assert event.target_id == staff.id
            assert event.company_id == company.id
            assert event.created_at is not None
            assert check.get(User, staff.id).role == "admin"
        finally:
            check.close()
    finally:
        db.close()
        close()


def test_staff_cannot_promote():
    client, session_factory, close = _client()
    db = session_factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        staff = invite_staff(db, company.id, "s@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(staff.id))}"}
        response = client.post(
            f"/companies/users/{admin.id}/promote-admin",
            headers=headers,
        )
        assert response.status_code == 403
        check = session_factory()
        try:
            assert check.query(AuditEvent).count() == 0
        finally:
            check.close()
    finally:
        db.close()
        close()


def test_cross_company_promote_is_forbidden():
    client, session_factory, close = _client()
    db = session_factory()
    try:
        _company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        _other, outsider = register_company(db, "Beta", "b@beta.test", "password2")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        response = client.post(
            f"/companies/users/{outsider.id}/promote-admin",
            headers=headers,
        )
        assert response.status_code == 403
        check = session_factory()
        try:
            assert check.get(User, outsider.id).role == "admin"
            assert check.query(AuditEvent).count() == 0
        finally:
            check.close()
    finally:
        db.close()
        close()


def test_promoting_an_admin_is_rejected():
    client, session_factory, close = _client()
    db = session_factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        staff = invite_staff(db, company.id, "s@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        first = client.post(f"/companies/users/{staff.id}/promote-admin", headers=headers)
        assert first.status_code == 200
        second = client.post(f"/companies/users/{staff.id}/promote-admin", headers=headers)
        assert second.status_code == 400
        assert second.json()["detail"] == "User is already an admin"
        check = session_factory()
        try:
            assert check.query(AuditEvent).count() == 1
        finally:
            check.close()
    finally:
        db.close()
        close()


def test_invite_sends_email(monkeypatch):
    sent = _capture_email(monkeypatch)
    client, session_factory, close = _client()
    db = session_factory()
    try:
        company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        rejected = client.post(
            "/companies/users/invite",
            json={"email": "s@acme.test", "password": "password1"},
            headers=headers,
        )
        assert rejected.status_code == 422
        invited = _invite(client, headers)
        assert invited["company_id"] == company.id
        assert len(sent) == 1
        assert sent[0]["to"] == ["s@acme.test"]
        assert sent[0]["subject"] == "Set your password for Acme"
        token = _token(sent[0])
        assert token
        check = session_factory()
        try:
            row = check.query(StaffInvite).one()
            assert row.used_at is None
            assert row.expires_at > datetime.utcnow()
            assert row.token_hash != token
        finally:
            check.close()
    finally:
        db.close()
        close()


def test_password_setup_activates_the_account(monkeypatch):
    sent = _capture_email(monkeypatch)
    client, session_factory, close = _client()
    db = session_factory()
    try:
        _company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        _invite(client, headers)
        token = _token(sent[0])
        page = client.get(f"/companies/invites/{token}")
        assert page.status_code == 200
        assert "Set your password" in page.text
        assert 'name="password"' in page.text

        done = client.post(
            f"/companies/invites/{token}",
            data={"password": "password1", "confirm": "password1"},
        )
        assert done.status_code == 200
        assert "Your staff account is active" in done.text

        check = session_factory()
        try:
            user = authenticate_user(check, "s@acme.test", "password1")
            assert user is not None
            assert user.role == "staff"
            assert user.is_active is True
            assert user.activated_at is not None
            assert check.query(StaffInvite).one().used_at is not None
        finally:
            check.close()

        again = client.post(
            f"/companies/invites/{token}/accept",
            json={"password": "password1"},
        )
        assert again.status_code == 400
        assert again.json()["detail"] == "This invite was already used."
        used = client.get(f"/companies/invites/{token}")
        assert used.status_code == 400
        assert "already used" in used.text
        assert "Resend invite" not in used.text
    finally:
        db.close()
        close()


def test_admin_resend_replaces_the_token(monkeypatch):
    sent = _capture_email(monkeypatch)
    client, session_factory, close = _client()
    db = session_factory()
    try:
        _company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        invited = _invite(client, headers)
        first = _token(sent[0])
        resent = client.post(
            f"/companies/users/{invited['id']}/resend-invite",
            headers=headers,
        )
        assert resent.status_code == 200
        assert resent.json()["is_active"] is False
        assert len(sent) == 2
        second = _token(sent[1])
        assert second != first

        old = client.post(
            f"/companies/invites/{first}/accept",
            json={"password": "password1"},
        )
        assert old.status_code == 400
        assert old.json()["detail"] == "This invite was already used."
        opened = client.post(
            f"/companies/invites/{second}/accept",
            json={"password": "password1"},
        )
        assert opened.status_code == 200
        assert opened.json()["role"] == "staff"
        assert opened.json()["is_active"] is True
        assert opened.json()["activated_at"] is not None
    finally:
        db.close()
        close()


def test_expired_token_is_rejected_and_can_be_resent(monkeypatch):
    sent = _capture_email(monkeypatch)
    client, session_factory, close = _client()
    db = session_factory()
    try:
        _company, admin = register_company(db, "Acme", "a@acme.test", "password1")
        headers = {"Authorization": f"Bearer {create_access_token(str(admin.id))}"}
        _invite(client, headers)
        token = _token(sent[0])
        check = session_factory()
        try:
            row = check.query(StaffInvite).one()
            row.expires_at = datetime.utcnow() - timedelta(hours=1)
            check.commit()
        finally:
            check.close()

        denied = client.post(
            f"/companies/invites/{token}/accept",
            json={"password": "password1"},
        )
        assert denied.status_code == 400
        assert denied.json()["detail"] == "This invite link has expired."
        page = client.get(f"/companies/invites/{token}")
        assert page.status_code == 400
        assert "This invite link has expired." in page.text
        assert "Resend invite" in page.text

        resent = client.post(f"/companies/invites/{token}/resend")
        assert resent.status_code == 200
        assert "We sent a new invite to s@acme.test" in resent.text
        fresh = _token(sent[-1])
        assert fresh != token
        still = client.post(
            f"/companies/invites/{token}/accept",
            json={"password": "password1"},
        )
        assert still.status_code == 400
        opened = client.post(
            f"/companies/invites/{fresh}/accept",
            json={"password": "password1"},
        )
        assert opened.status_code == 200
        assert opened.json()["is_active"] is True
        assert opened.json()["role"] == "staff"
    finally:
        db.close()
        close()
