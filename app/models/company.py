"""Company table — one tenant per embedded chat."""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String

from app.db.base import Base


class Company(Base):
    """A customer of OmniResolve. The api_key identifies their chat widget."""

    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    api_key = Column(String(64), unique=True, index=True, nullable=False)
    # Naive UTC. The column has no timezone.
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
