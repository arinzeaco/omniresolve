"""SQLAlchemy declarative base.

Every model in app/models inherits from Base. SQLAlchemy then
collects all table metadata on Base.metadata so we can create
tables at startup with Base.metadata.create_all().
"""

from sqlalchemy.orm import declarative_base

Base = declarative_base()
