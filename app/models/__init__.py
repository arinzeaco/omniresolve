"""SQLAlchemy models (database tables).

Import every model here so Base.metadata knows about all tables
when the app starts and creates them.
"""

from app.db.base import Base
from app.models.audit_event import AuditEvent
from app.models.company import Company
from app.models.document import Document
from app.models.item import Item
from app.models.staff_invite import StaffInvite
from app.models.user import User
from app.models.widget_key import WidgetKey

__all__ = [
    "AuditEvent",
    "Base",
    "Company",
    "Document",
    "Item",
    "StaffInvite",
    "User",
    "WidgetKey",
]
