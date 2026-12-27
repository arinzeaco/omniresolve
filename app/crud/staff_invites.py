"""Staff invite tokens. The plain token is returned once and only the hash is stored."""

import hashlib
import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password
from app.models.audit_event import AuditEvent
from app.models.staff_invite import StaffInvite
from app.models.user import User
from app.services.mail import send_plain_email

logger = logging.getLogger(__name__)

INVITE_HOURS = 48


class InviteError(Exception):
    """A token the caller cannot use. `code` is ready, expired, used, or invalid."""

    def __init__(self, message: str, status_code: int, code: str):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.utcnow()


def find_invite(db: Session, token: str) -> StaffInvite | None:
    """The invite row for this plain token, or None."""
    if not token:
        return None
    return db.query(StaffInvite).filter(StaffInvite.token_hash == _hash_token(token)).first()


def invite_status(db: Session, token: str) -> str:
    """ready, expired, used, or invalid. Does not change the row."""
    row = find_invite(db, token)
    if row is None:
        return "invalid"
    if row.used_at is not None:
        return "used"
    if row.expires_at <= _now():
        return "expired"
    return "ready"


def _issue_token(db: Session, user: User, invited_by: int) -> str:
    """Retire open links for this user and store a new 48-hour token. Returns the plain token."""
    now = _now()
    open_rows = (
        db.query(StaffInvite)
        .filter(StaffInvite.user_id == user.id, StaffInvite.used_at.is_(None))
        .all()
    )
    for row in open_rows:
        row.used_at = now
    token = secrets.token_urlsafe(32)
    db.add(
        StaffInvite(
            company_id=user.company_id,
            user_id=user.id,
            email=user.email,
            token_hash=_hash_token(token),
            expires_at=now + timedelta(hours=INVITE_HOURS),
            created_at=now,
            invited_by=invited_by,
        )
    )
    db.flush()
    return token


def create_pending_staff(db: Session, company_id: int, invited_by: int, email: str) -> tuple[User, str]:
    """Create an inactive staff user and a fresh invite token."""
    from app.crud.users import get_user_by_email

    normalized = email.strip().lower()
    existing = get_user_by_email(db, normalized)
    if existing is not None:
        if existing.company_id == company_id and not existing.is_active and existing.activated_at is None:
            raise ValueError("An invite is already pending for this email")
        raise ValueError("Email already registered")
    user = User(
        email=normalized,
        hashed_password=hash_password(secrets.token_urlsafe(32)),
        is_active=False,
        company_id=company_id,
        role="staff",
    )
    db.add(user)
    db.flush()
    token = _issue_token(db, user, invited_by)
    db.commit()
    db.refresh(user)
    return user, token


def resend_pending_invite(db: Session, user: User, invited_by: int) -> str:
    """New token for a staff member who has not activated. Raises ValueError otherwise."""
    has_invite = db.query(StaffInvite).filter(StaffInvite.user_id == user.id).first() is not None
    pending = (
        user.role == "staff"
        and not user.is_active
        and user.activated_at is None
        and has_invite
    )
    if not pending:
        raise ValueError("This account is not a pending invite")
    token = _issue_token(db, user, invited_by)
    db.commit()
    return token


def resend_from_token(db: Session, token: str) -> tuple[User, str]:
    """New link for the account on this invite, including an expired or replaced link."""
    row = find_invite(db, token)
    if row is None:
        raise InviteError("This invite link is invalid.", 400, "invalid")
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        raise InviteError("This invite link is invalid.", 400, "invalid")
    if user.is_active or user.activated_at is not None:
        raise InviteError("This account is already active. Sign in instead.", 400, "used")
    try:
        plain = resend_pending_invite(db, user, row.invited_by)
    except ValueError as exc:
        raise InviteError(str(exc), 400, "invalid") from exc
    return user, plain


def accept_invite(db: Session, token: str, password: str) -> User:
    """Set the password and activate the staff account. Raises InviteError when the link cannot be used."""
    password = (password or "").strip()
    if len(password) < 8:
        raise InviteError("Password must be at least 8 characters.", 400, "invalid")
    row = find_invite(db, token)
    status = invite_status(db, token)
    if status == "invalid":
        raise InviteError("This invite link is invalid.", 400, "invalid")
    if status == "used":
        raise InviteError("This invite was already used.", 400, "used")
    if status == "expired":
        raise InviteError("This invite link has expired.", 400, "expired")
    user = db.query(User).filter(User.id == row.user_id).first()
    if user is None:
        raise InviteError("This invite link is invalid.", 400, "invalid")
    now = _now()
    user.hashed_password = hash_password(password)
    user.is_active = True
    user.activated_at = now
    if user.role != "admin":
        user.role = "staff"
    row.used_at = now
    db.commit()
    db.refresh(user)
    return user


def invite_link(token: str) -> str:
    """Absolute URL of the set-password page."""
    base = settings.public_base_url.rstrip("/")
    return f"{base}/companies/invites/{token}"


def send_staff_invite(email: str, company_name: str, token: str) -> None:
    """Email the set-password link. Raises RuntimeError when Resend cannot send it."""
    link = invite_link(token)
    send_plain_email(
        email,
        f"Set your password for {company_name}",
        (
            f"You were invited to join {company_name} on OmniResolve.\n\n"
            f"Set your password here (this link expires in {INVITE_HOURS} hours):\n"
            f"{link}\n\n"
            "If you did not expect this invite, you can ignore this email."
        ),
    )


def promote_to_admin(db: Session, actor: User, target: User) -> User:
    """Change staff to admin and store who did it and when."""
    if target.role == "admin":
        raise ValueError("User is already an admin")
    now = _now()
    target.role = "admin"
    db.add(
        AuditEvent(
            action="promote_admin",
            actor_id=actor.id,
            target_id=target.id,
            company_id=actor.company_id,
            created_at=now,
        )
    )
    db.commit()
    db.refresh(target)
    logger.info(
        "user %s promoted user %s to admin at %s",
        actor.id,
        target.id,
        now.isoformat(),
    )
    return target
