"""Item table — support tickets."""

import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)

from app.db.base import Base


class TicketStatus(str, enum.Enum):
    """Ticket lifecycle. Postgres stores the member name, not the value."""

    PROCESSING = "processing"
    PENDING_APPROVAL = "pending_approval"
    RESOLVED = "resolved"
    OPEN = "open"


class Item(Base):
    """Support ticket row. `action` stores the graph field action_taken."""

    __tablename__ = "items"
    # A ticket is owned by one company or one person, never both and never neither.
    __table_args__ = (
        CheckConstraint(
            "(company_id IS NOT NULL AND user_id IS NULL) OR "
            "(company_id IS NULL AND user_id IS NOT NULL)",
            name="ck_items_one_owner",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    ticket_text = Column(Text, nullable=False)
    ticket_type = Column(String(50), nullable=False, index=True)
    category = Column(String(100), nullable=True)
    diagnosis = Column(Text, nullable=True)
    action = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    email = Column(String(255), nullable=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)
    staff_confirmed_repeat = Column(Boolean, default=False, nullable=True)
    csat_score = Column(Integer, nullable=True)  # 1–5, null until customer rates
    # ORM enum only. Names are stored as strings; there is no CHECK constraint.
    status = Column(
        Enum(
            TicketStatus,
            values_callable=lambda members: [member.name for member in members],
            native_enum=True,
            create_constraint=False,
            length=50,
        ),
        nullable=True,
        index=True
    )
    # Naive UTC. The column has no timezone.
    timestamp = Column(DateTime, nullable=True, default=datetime.utcnow)
