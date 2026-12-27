"""Company database operations."""

import secrets
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.company import Company
from app.models.user import User


def get_company(db: Session, company_id: int) -> Company | None:
    """Return one company, or None when the id is missing."""
    return db.query(Company).filter(Company.id == company_id).first()


def get_company_by_name(db: Session, name: str) -> Company | None:
    """Return the company with this name, if one exists."""
    return db.query(Company).filter(Company.name == name).first()


def get_company_by_api_key(db: Session, api_key: str) -> Company | None:
    """Return the company that owns this chat key."""
    key = (api_key or "").strip()
    if not key:
        return None
    return db.query(Company).filter(Company.api_key == key).first()


def _new_api_key(db: Session) -> str:
    for _ in range(5):
        key = secrets.token_urlsafe(32)
        if get_company_by_api_key(db, key) is None:
            return key
    raise RuntimeError("Could not generate a unique api_key")


def create_company(db: Session, name: str) -> Company:
    """Insert a company with a new api_key and commit."""
    company = Company(name=name.strip(), api_key=_new_api_key(db))
    db.add(company)
    db.commit()
    db.refresh(company)
    return company


def register_company(db: Session, name: str, email: str, password: str) -> tuple[Company, User]:
    """Create a company and its first admin in one transaction."""
    from app.crud.users import get_user_by_email

    normalized = email.lower()
    if get_user_by_email(db, normalized) is not None:
        raise ValueError("Email already registered")
    company = Company(name=name.strip(), api_key=_new_api_key(db))
    db.add(company)
    db.flush()
    # The account created with the company is its admin. Invites are staff.
    user = User(
        email=normalized,
        hashed_password=hash_password(password),
        is_active=True,
        company_id=company.id,
        role="admin",
        activated_at=datetime.utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(company)
    db.refresh(user)
    return company, user
