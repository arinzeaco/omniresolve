"""Plain-text email through Resend. Callers handle a missing key or a send failure."""

import os

import resend

from app.core.config import settings


def send_plain_email(to: str, subject: str, text: str) -> None:
    """Send one plain-text message. Raises RuntimeError when Resend cannot send it."""
    api_key = os.environ.get("RESEND_API_KEY", "").strip() or settings.resend_api_key.strip()
    if not api_key:
        raise RuntimeError("RESEND_API_KEY is not set")
    sender = (
        os.environ.get("RESEND_FROM_EMAIL", "").strip()
        or settings.resend_from_email.strip()
        or "OmniResolve <onboarding@resend.dev>"
    )
    resend.api_key = api_key
    resend.Emails.send(
        {
            "from": sender,
            "to": [to],
            "subject": subject,
            "text": text,
        }
    )
