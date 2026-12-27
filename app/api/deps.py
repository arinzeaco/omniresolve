"""Shared FastAPI dependencies."""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWTError
from sqlalchemy.orm import Session

from app import crud
from app.core.config import settings
from app.core.rate_limit import RateLimiter
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.user import User

# auto_error=False so a missing header gets the same 401 as a bad token.
bearer_scheme = HTTPBearer(auto_error=False)

# Shared window for public POST /tickets/.
limit_tickets = RateLimiter(
    max_requests=settings.ticket_rate_limit,
    window_seconds=settings.ticket_rate_window_seconds,
)


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Staff user for a Bearer token. Missing, bad, or inactive tokens are 401."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if creds is None or not creds.credentials:
        raise credentials_exception
    try:
        payload = decode_access_token(creds.credentials)
        subject = payload.get("sub")
        if subject is None:
            raise credentials_exception
        user_id = int(subject)
    except (PyJWTError, TypeError, ValueError):
        raise credentials_exception

    user = crud.get_user(db, user_id)
    if user is None or not user.is_active:
        raise credentials_exception
    return user


def get_optional_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    """The Bearer user when a token is sent. A missing header stays anonymous."""
    if creds is None or not creds.credentials:
        return None
    return get_current_user(creds, db)


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    """Company admin. Staff tokens are 403."""
    if current_user.role != "admin" or current_user.company_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin only",
        )
    return current_user
