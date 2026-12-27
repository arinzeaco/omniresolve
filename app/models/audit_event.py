"""Record of an admin action. One row is who did what, to whom, and when."""

from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String

from app.db.base import Base


class AuditEvent(Base):
    """A stored log entry. Promotion writes action `promote_admin`."""

    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True)
    action = Column(String(50), nullable=False, index=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    target_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
