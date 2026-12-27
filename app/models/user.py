"""User table — company accounts, admin or staff."""

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String

from app.db.base import Base


class User(Base):
    """Company account. The API response never includes hashed_password."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    role = Column(String(20), default="staff", nullable=False)  # "admin" or "staff"
    # Null only while an emailed invite has not set a password.
    activated_at = Column(DateTime, nullable=True)
