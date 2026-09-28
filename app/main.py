from fastapi import FastAPI

from app import crud, schemas
from app.api.auth import router as auth_router
from app.api.routes import router as item_router
from app.api.tickets import router as ticket_router
from app.core.config import settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models import Item, User  # noqa: F401 — register tables on Base.metadata

Base.metadata.create_all(bind=engine)


def _seed_staff() -> None:
    email = settings.first_superuser.strip()
    password = settings.first_superuser_password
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
