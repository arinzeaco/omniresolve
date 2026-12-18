"""Hashed FAQ widget key. The plain key is never stored."""

from datetime import datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String

from app.db.base import Base


class WidgetKey(Base):
    """One widget key for a company or a personal account."""

    __tablename__ = "widget_keys"
    __table_args__ = (
        CheckConstraint(
            "(company_id IS NOT NULL AND user_id IS NULL) OR "
            "(company_id IS NULL AND user_id IS NOT NULL)",
            name="ck_widget_keys_one_owner",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    key_hash = Column(String(64), unique=True, nullable=False)
    key_prefix = Column(String(12), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
