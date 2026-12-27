"""FAQ widget keys. Only the hash is stored."""

import secrets

from sqlalchemy.orm import Session

from app.core.security import hash_widget_key
from app.models.user import User
from app.models.widget_key import WidgetKey


def get_widget_key_for_owner(
    db: Session,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> WidgetKey | None:
    """The key row for this company or this personal account."""
    query = db.query(WidgetKey)
    if company_id is not None and user_id is None:
        return query.filter(WidgetKey.company_id == company_id).first()
    if user_id is not None and company_id is None:
        return query.filter(WidgetKey.user_id == user_id).first()
    return None


def regenerate_widget_key(
    db: Session,
    *,
    company_id: int | None = None,
    user_id: int | None = None,
) -> tuple[str, WidgetKey]:
    """Replace this account's widget key. The plain key is returned once."""
    if (company_id is None) == (user_id is None):
        raise ValueError("Widget key needs one owner")
    plain = _new_plain_key(db)
    row = get_widget_key_for_owner(db, company_id=company_id, user_id=user_id)
    if row is None:
        row = WidgetKey(company_id=company_id, user_id=user_id, key_hash="", key_prefix="")
        db.add(row)
    row.key_hash = hash_widget_key(plain)
    row.key_prefix = plain[:8]
    db.commit()
    db.refresh(row)
    return plain, row


def owner_for_widget_key(db: Session, api_key: str) -> tuple[int | None, int | None]:
    """Company or personal user for this plain key. A miss is (None, None)."""
    key = (api_key or "").strip()
    if not key:
        return None, None
    row = db.query(WidgetKey).filter(WidgetKey.key_hash == hash_widget_key(key)).first()
    if row is None:
        return None, None
    if row.company_id is not None:
        return row.company_id, None
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None or not user.is_active or user.company_id is not None:
        return None, None
    return None, user.id


def _new_plain_key(db: Session) -> str:
    """A new random key whose hash is not already stored."""
    for _ in range(5):
        plain = secrets.token_urlsafe(32)
        taken = (
            db.query(WidgetKey).filter(WidgetKey.key_hash == hash_widget_key(plain)).first()
        )
        if taken is None:
            return plain
    raise RuntimeError("Could not generate a unique widget key")
