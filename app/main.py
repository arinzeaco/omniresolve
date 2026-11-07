"""Create tables, seed the staff user, and mount the routers."""

from fastapi import FastAPI

from app import crud, schemas
from app.api.auth import router as auth_router
from app.api.routes import router as item_router
from app.api.tickets import router as ticket_router
from app.core.config import settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models import Item, User  # noqa: F401 — register tables on Base.metadata
from app.services.qdrant_service import ensure_collection

# Import-time create_all: a down database fails the process before it serves.
Base.metadata.create_all(bind=engine)
try:
    ensure_collection()
except Exception as exc:
    # Tickets still persist in Postgres when Qdrant is down.
    print(f"Qdrant collection init skipped: {exc}")


def _seed_staff() -> None:
    """Insert the env staff user when that email is not already stored."""
    email = settings.first_superuser.strip()
    password = settings.first_superuser_password
    # An empty env pair means there is no seed user.
    if not email or not password:
        return
    db = SessionLocal()
    try:
        if crud.get_user_by_email(db, email) is None:
            crud.create_user(
                db,
                schemas.UserCreate(email=email, password=password),
            )
    finally:
        db.close()


_seed_staff()

app = FastAPI(title="OmniResolve")
app.include_router(auth_router)
app.include_router(ticket_router)
app.include_router(item_router)
