"""Password hashing (bcrypt), widget-key hashing, and JWT helpers.

Routers never hash or decode tokens themselves — they call these functions.
"""

import hashlib
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import settings


def hash_password(password: str) -> str:
    """Turn a plain password into a bcrypt hash before saving it."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """Return True if the plain password matches the stored hash."""
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


def hash_widget_key(api_key: str) -> str:
    """SHA-256 hex of a widget key. Callers must not log the plain key."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def create_access_token(subject: str) -> str:
    """Build a JWT. `subject` is usually the user id as a string."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    payload = {"sub": subject, "exp": expire}
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


def decode_access_token(token: str) -> dict:
    """Decode and verify a JWT. Raises jwt.PyJWTError if it is invalid/expired."""
    return jwt.decode(token, settings.secret_key, algorithms=[settings.algorithm])
