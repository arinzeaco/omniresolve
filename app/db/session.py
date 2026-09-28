"""Engine and session factory.

- engine: the actual connection to SQLite (or another DB via DATABASE_URL)
- SessionLocal: call this to open a short-lived session per request
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

# SQLite only allows one thread by default. FastAPI uses multiple threads,
# so we disable that check when the URL is sqlite.
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}

engine = create_engine(settings.database_url, connect_args=connect_args)

# autocommit/autoflush stay off so we control when data is written.
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    """Yield a short-lived session for a single request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
