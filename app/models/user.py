"""User table — staff accounts (management side only)."""

from sqlalchemy import Boolean, Column, Integer, String

from app.db.base import Base


class User(Base):
    """Staff account. The API response never includes hashed_password."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
