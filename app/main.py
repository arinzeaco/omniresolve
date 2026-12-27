"""Create tables, seed the staff user, and mount the routers."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text

from app import crud, schemas
from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.companies import router as company_router
from app.api.documents import router as document_router
from app.api.routes import router as item_router
from app.api.tickets import router as ticket_router
from app.api.widget import router as widget_router
from app.core.config import settings
from app.db.base import Base
from app.db.session import SessionLocal, engine
from app.models import (  # noqa: F401 — register tables on Base.metadata
    AuditEvent,
    Company,
    Document,
    Item,
    StaffInvite,
    User,
    WidgetKey,
)
from app.services.qdrant_service import ensure_collection

# Import-time create_all: a down database fails the process before it serves.
Base.metadata.create_all(bind=engine)


def _add_column(table: str, column: str, ddl: str) -> None:
    """Add a column when the table already existed before this model change."""
    columns = {item["name"] for item in inspect(engine).get_columns(table)}
    if column in columns:
        return
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))


def _clear_plaintext_user_keys() -> None:
    """Drop leftover plain widget keys. New keys live only as hashes."""
    columns = {item["name"] for item in inspect(engine).get_columns("users")}
    if "api_key" not in columns:
        return
    with engine.begin() as conn:
        conn.execute(text("UPDATE users SET api_key = NULL WHERE api_key IS NOT NULL"))


def _add_unique_index(table: str, name: str, column: str) -> None:
    """Add a unique index when this database was created before the column existed."""
    existing = {item["name"] for item in inspect(engine).get_indexes(table)}
    if name in existing:
        return
    with engine.begin() as conn:
        conn.execute(text(f"CREATE UNIQUE INDEX {name} ON {table} ({column})"))


def _add_check(table: str, name: str, expression: str) -> None:
    """Add a check constraint when this database was created before it existed."""
    existing = {item["name"] for item in inspect(engine).get_check_constraints(table)}
    if name in existing:
        return
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expression})"))


if "users" in inspect(engine).get_table_names():
    _add_column("users", "company_id", "company_id INTEGER")
    _add_column("users", "role", "role VARCHAR(20) NOT NULL DEFAULT 'staff'")
    _add_column("users", "activated_at", "activated_at TIMESTAMP")
    _clear_plaintext_user_keys()
if "items" in inspect(engine).get_table_names():
    _add_column("items", "company_id", "company_id INTEGER")
    _add_column("items", "user_id", "user_id INTEGER")
    _add_check(
        "items",
        "ck_items_one_owner",
        "(company_id IS NOT NULL AND user_id IS NULL) OR "
        "(company_id IS NULL AND user_id IS NOT NULL)",
    )
    _add_column("items", "email", "email VARCHAR(255)")
    _add_column("items", "staff_confirmed_repeat", "staff_confirmed_repeat BOOLEAN")
    _add_column("items", "csat_score", "csat_score INTEGER")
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
        company = crud.get_company_by_name(db, "OmniResolve")
        if company is None:
            company = crud.create_company(db, "OmniResolve")
        user = crud.get_user_by_email(db, email)
        if user is None:
            # The seeded login is this company's admin.
            crud.create_user(
                db,
                schemas.UserCreate(email=email, password=password),
                company_id=company.id,
                role="admin",
            )
        else:
            changed = False
            if user.company_id is None:
                user.company_id = company.id
                changed = True
            # Only the OmniResolve seed account is promoted. A user already
            # attached to another company keeps that company's role.
            if user.company_id == company.id and user.role != "admin":
                user.role = "admin"
                changed = True
            if changed:
                db.commit()
    finally:
        db.close()


_seed_staff()

app = FastAPI(title="OmniResolve")
# The staff dashboard is a separate origin. Authorization is a header, not a cookie.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in settings.cors_origins.split(",")
        if origin.strip()
    ],
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth_router)
app.include_router(company_router)
app.include_router(chat_router)
app.include_router(document_router)
app.include_router(widget_router)
app.include_router(ticket_router)
app.include_router(item_router)
