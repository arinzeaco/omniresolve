"""Uploaded PDF metadata. The file itself lives in object storage."""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text

from app.db.base import Base


class Document(Base):
    """One PDF version. Exactly one of company_id or user_id is set."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "(company_id IS NOT NULL AND user_id IS NULL) OR "
            "(company_id IS NULL AND user_id IS NOT NULL)",
            name="ck_documents_one_owner",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    filename = Column(String(255), nullable=False)
    r2_key = Column(String(512), unique=True, nullable=False)
    status = Column(String(20), nullable=False, default="processing")
    widget_enabled = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
