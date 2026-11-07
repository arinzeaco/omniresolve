"""Item table — support tickets."""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.db.base import Base


class Item(Base):
    """Support ticket row. `action` stores the graph field action_taken."""

    __tablename__ = "items"

    id = Column(Integer, primary_key=True, index=True)
    ticket_text = Column(Text, nullable=False)
    ticket_type = Column(String(50), nullable=False, index=True)
    category = Column(String(100), nullable=True)
    diagnosis = Column(Text, nullable=True)
    action = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    status = Column(String(50), nullable=True, index=True)
    # Naive UTC. The column has no timezone.
    timestamp = Column(DateTime, nullable=True, default=datetime.utcnow)
