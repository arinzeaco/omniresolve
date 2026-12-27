"""User database operations — staff accounts only."""

from datetime import datetime

from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.models.user import User
from app.schemas.user import UserCreate, UserUpdate


def get_user(db: Session, user_id: int) -> User | None:
    """Return one staff user, or None when the id is missing."""
    return db.query(User).filter(User.id == user_id).first()


def get_user_by_email(db: Session, email: str) -> User | None:
    """Look up a staff user. The email is matched in lowercase."""
    return db.query(User).filter(User.email == email.lower()).first()


def get_users(db: Session, skip: int = 0, limit: int = 10) -> list[User]:
    """Page of staff users in id order."""
    return db.query(User).offset(skip).limit(limit).all()


def get_company_users(db: Session, company_id: int) -> list[User]:
    """Users in one company, in id order."""
    return (
        db.query(User)
        .filter(User.company_id == company_id)
        .order_by(User.id)
        .all()
    )


def get_company_user(db: Session, user_id: int, company_id: int) -> User | None:
    """One user in this company, or None."""
    return (
        db.query(User)
        .filter(User.id == user_id, User.company_id == company_id)
        .first()
    )


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    """Return the staff user if email + password match, otherwise None."""
    user = get_user_by_email(db, email)
    if user is None or not user.is_active:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user


def create_user(
    db: Session,
    user: UserCreate,
    company_id: int | None = None,
    role: str = "staff",
) -> User:
    """Insert a company user. The password is stored as a bcrypt hash."""
    db_user = User(
        email=user.email.lower(),
        hashed_password=hash_password(user.password),
        company_id=company_id,
        role=role,
        activated_at=datetime.utcnow(),
    )
    db.add(db_user)
    db.commit()
    db.refresh(db_user)
    return db_user


def update_user(db: Session, db_user: User, user: UserUpdate) -> User:
    """Apply a partial update. A new password is hashed before it is saved."""
    data = user.model_dump(exclude_unset=True)
    password = data.pop("password", None)
    if "email" in data and data["email"]:
        data["email"] = data["email"].lower()
    for field, value in data.items():
        setattr(db_user, field, value)
    if password:
        db_user.hashed_password = hash_password(password)
    db.commit()
    db.refresh(db_user)
    return db_user


def register_personal(db: Session, email: str, password: str) -> User:
    """Create a normal account with no company. Duplicate emails are rejected."""
    normalized = email.lower()
    if get_user_by_email(db, normalized) is not None:
        raise ValueError("Email already registered")
    user = User(
        email=normalized,
        hashed_password=hash_password(password),
        is_active=True,
        company_id=None,
        role="user",
        activated_at=datetime.utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def invite_staff(db: Session, company_id: int, email: str, password: str) -> User:
    """Add a staff user to this company. Duplicate emails are rejected."""
    normalized = email.lower()
    if get_user_by_email(db, normalized) is not None:
        raise ValueError("Email already registered")
    user = User(
        email=normalized,
        hashed_password=hash_password(password),
        is_active=True,
        company_id=company_id,
        role="staff",
        activated_at=datetime.utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def delete_user(db: Session, db_user: User) -> None:
    """Delete the staff row and commit."""
    db.delete(db_user)
    db.commit()
