"""SQLAlchemy models (database tables).

Import every model here so Base.metadata knows about all tables
when the app starts and creates them.
"""

from app.db.base import Base
from app.models.company import Company
from app.models.document import Document
from app.models.item import Item
from app.models.user import User
from app.models.widget_key import WidgetKey

__all__ = ["Base", "Company", "Document", "Item", "User", "WidgetKey"]
