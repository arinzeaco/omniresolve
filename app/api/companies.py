"""Company registration and admin user management."""

import html

from fastapi import APIRouter, Depends, Form, HTTPException, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud, schemas
from app.api.deps import get_current_admin
from app.core.security import create_access_token
from app.crud.staff_invites import (
    InviteError,
    accept_invite,
    create_pending_staff,
    find_invite,
    invite_status,
    promote_to_admin,
    resend_from_token,
    resend_pending_invite,
    send_staff_invite,
)
from app.db.session import get_db
from app.models.user import User

router = APIRouter(prefix="/companies", tags=["companies"])


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.CompanyRegisterResponse,
)
def register_company(body: schemas.CompanyRegister, db: Session = Depends(get_db)):
    """Create a company, its first admin, and a login token."""
    try:
        company, user = crud.register_company(db, body.name, body.email, body.password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return schemas.CompanyRegisterResponse(
        company_id=company.id,
        name=company.name,
        api_key=company.api_key,
        created_at=company.created_at,
        access_token=create_access_token(str(user.id)),
        role=user.role,
    )


def _same_company_user(db: Session, user_id: int, current_user: User) -> User:
    """Target in this company. Missing is 404. Another company is 403."""
    target = crud.get_user(db, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if target.company_id != current_user.company_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is in another company",
        )
    return target


def _email_invite(db: Session, user: User, token: str) -> None:
    """Send the set-password link. A Resend failure is 502 and the invite row stays."""
    company = crud.get_company(db, user.company_id)
    name = company.name if company is not None else "your company"
    try:
        send_staff_invite(user.email, name, token)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


def _html(title: str, heading: str, body: str, status_code: int = 200) -> HTMLResponse:
    """Small standalone page. `body` is HTML built in this module."""
    document = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font:16px/1.45 system-ui,sans-serif;margin:0;background:#f4f7f5;color:#14241c}"
        "main{max-width:440px;margin:48px auto;padding:24px;background:#fff;border-radius:12px}"
        "label{display:block;margin:12px 0 4px}input{width:100%;box-sizing:border-box;padding:8px}"
        "button{margin-top:16px;padding:8px 14px}.error{color:#8a1f1f}</style></head><body><main>"
        f"<h1>{html.escape(heading)}</h1>{body}</main></body></html>"
    )
    return HTMLResponse(document, status_code=status_code)


def _password_form(token: str, error: str | None) -> str:
    message = (
        f'<p class="error">{html.escape(error)}</p>'
        if error
        else "<p>Choose a password to activate your staff account.</p>"
    )
    action = html.escape(f"/companies/invites/{token}", quote=True)
    return (
        f"{message}<form method=\"post\" action=\"{action}\">"
        '<label for="password">Password</label>'
        '<input id="password" name="password" type="password" required minlength="8" autocomplete="new-password">'
        '<label for="confirm">Confirm password</label>'
        '<input id="confirm" name="confirm" type="password" required minlength="8" autocomplete="new-password">'
        '<button type="submit">Activate account</button></form>'
    )


def _resend_offer(token: str, message: str) -> str:
    action = html.escape(f"/companies/invites/{token}/resend", quote=True)
    return (
        f'<p class="error">{html.escape(message)}</p>'
        "<p>If this account is still waiting to be activated, we can email a new link.</p>"
        f'<form method="post" action="{action}"><button type="submit">Resend invite</button></form>'
    )


def _invite_page(db: Session, token: str, error: str | None = None) -> HTMLResponse:
    """Set-password form, or an error with a resend offer when the link cannot be used."""
    kind = invite_status(db, token)
    if kind == "ready":
        code = status.HTTP_400_BAD_REQUEST if error else status.HTTP_200_OK
        return _html("Set your password", "Set your password", _password_form(token, error), code)
    if kind == "invalid":
        message = error or "This invite link is invalid."
        return _html("Invite", "Invite", f'<p class="error">{html.escape(message)}</p>', 400)
    row = find_invite(db, token)
    user = crud.get_user(db, row.user_id) if row is not None else None
    pending = user is not None and not user.is_active and user.activated_at is None
    if kind == "expired":
        message = "This invite link has expired."
    elif pending:
        message = "This invite link was already used."
    else:
        return _html(
            "Invite",
            "Invite",
            '<p class="error">This invite link was already used.</p>'
            "<p>This account is already active. Sign in with the password you set.</p>",
            400,
        )
    return _html("Invite", "Invite", _resend_offer(token, message), 400)


@router.post(
    "/users/invite",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.UserResponse,
)
def invite_staff_by_email(
    body: schemas.StaffInviteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Email a set-password link. The account stays inactive until that link is used."""
    try:
        user, token = create_pending_staff(
            db,
            current_user.company_id,
            current_user.id,
            body.email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _email_invite(db, user, token)
    return user


@router.post("/users/{user_id}/promote-admin", response_model=schemas.UserResponse)
def promote_staff_to_admin(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Change a staff member in this company to admin."""
    target = _same_company_user(db, user_id, current_user)
    try:
        return promote_to_admin(db, current_user, target)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/users/{user_id}/resend-invite", response_model=schemas.UserResponse)
def resend_staff_invite(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Email a new link for a staff account that has not set a password."""
    target = _same_company_user(db, user_id, current_user)
    try:
        token = resend_pending_invite(db, target, current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _email_invite(db, target, token)
    return target


@router.get("/users", response_model=list[schemas.UserResponse])
def list_company_users(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Admin list of users in this company."""
    return crud.get_company_users(db, current_user.company_id)


@router.patch("/users/{user_id}", response_model=schemas.UserResponse)
def update_company_user(
    user_id: int,
    body: schemas.UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin),
):
    """Admin updates a user in this company."""
    target = crud.get_company_user(db, user_id, current_user.company_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if body.is_active is False and target.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot deactivate yourself",
        )
    if body.email:
        existing = crud.get_user_by_email(db, body.email)
        if existing is not None and existing.id != target.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
    return crud.update_user(db, target, body)


@router.get("/invites/{token}", response_class=HTMLResponse)
def read_staff_invite(token: str, db: Session = Depends(get_db)):
    """Page where the invited person sets a password."""
    return _invite_page(db, token)


@router.post("/invites/{token}", response_class=HTMLResponse)
def submit_staff_invite(
    token: str,
    password: str = Form(""),
    confirm: str = Form(""),
    db: Session = Depends(get_db),
):
    """Form post from the set-password page."""
    if invite_status(db, token) != "ready":
        return _invite_page(db, token)
    password = password.strip()
    confirm = confirm.strip()
    if password != confirm:
        return _html(
            "Set your password",
            "Set your password",
            _password_form(token, "Those passwords do not match."),
            status.HTTP_400_BAD_REQUEST,
        )
    try:
        accept_invite(db, token, password)
    except InviteError as exc:
        return _invite_page(db, token, error=exc.message)
    return _html(
        "Account active",
        "Account active",
        "<p>Your staff account is active. You can sign in.</p>",
    )


@router.post("/invites/{token}/accept", response_model=schemas.UserResponse)
def accept_staff_invite(
    token: str,
    body: schemas.InviteAccept,
    db: Session = Depends(get_db),
):
    """Set the password from JSON and activate the staff account."""
    try:
        return accept_invite(db, token, body.password)
    except InviteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.post("/invites/{token}/resend", response_class=HTMLResponse)
def resend_staff_invite_from_link(token: str, db: Session = Depends(get_db)):
    """Email a new link when the page's token is expired or already replaced."""
    try:
        user, new_token = resend_from_token(db, token)
    except InviteError as exc:
        return _html(
            "Invite",
            "Invite",
            f'<p class="error">{html.escape(exc.message)}</p>',
            exc.status_code,
        )
    try:
        _email_invite(db, user, new_token)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Could not send the invite email."
        return _html("Invite", "Invite", f'<p class="error">{html.escape(detail)}</p>', exc.status_code)
    return _html(
        "Invite sent",
        "Invite sent",
        f"<p>We sent a new invite to {html.escape(user.email)}. The link expires in 48 hours.</p>",
    )
