"""Nodes for triage, billing, refund approval, and the knowledge base.

Tool calls are appended to TOOL_LOG and also returned as AIMessage text.
post_refund runs only from refund_node, after staff approval.
validate_email_node runs before diagnosis and billing and may ask for an email.
"""

import os
import re
from datetime import datetime, timedelta

import resend
from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama
from langgraph.types import interrupt

from app.core.config import settings
from agent.state import (
    TRIAGE_CATEGORIES,
    TicketState,
    parse_action,
    parse_triage_category,
)

# temperature 0 keeps classification stable across retries.
llm = ChatOllama(model="llama3.2:3b", temperature=0.0)

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
# First number in the text, with or without a dollar sign.
AMOUNT_RE = re.compile(r"\$?\s*(\d+(?:\.\d{1,2})?)")

# In-process log of tool calls. Tests read it; it is not persisted.
TOOL_LOG: list[dict] = []


MISSING_EMAIL_MESSAGE = (
    "Thank you for your complaint. Could you please provide your email "
    "address so we can follow up?"
)


def validate_email_node(state: TicketState) -> dict:
    """Stop for an email before diagnosis or billing when the payload has none.

    On resume the address is written to the ticket row before this node returns,
    so a later failure still leaves it stored.
    """
    email = (state.email or "").strip()
    if email:
        return {"email": email}

    while not email:
        resumed = interrupt(
            {
                "type": "missing_data",
                "field": "email",
                "message": MISSING_EMAIL_MESSAGE,
            }
        )
        if isinstance(resumed, dict):
            email = str(resumed.get("email") or "").strip()
        else:
            email = str(resumed or "").strip()

    # Lazy import: ticket processing loads the graph, and the graph loads this module.
    from app.services.ticket_processing import _sync_item, _ticket_db

    db = _ticket_db.get()
    if db is not None and state.ticket_id is not None:
        from app import crud
        from app.models.item import TicketStatus

        if state.company_id is not None:
            item = crud.get_item_for_company(db, int(state.ticket_id), state.company_id)
        elif state.user_id is not None:
            item = crud.get_item_for_user(db, int(state.ticket_id), state.user_id)
        else:
            item = None
        if item is not None:
            current = (
                item.status
                if isinstance(item.status, TicketStatus)
                else TicketStatus.PROCESSING
            )
            _sync_item(db, item, {"email": email}, current)
    return {"email": email}


def extract_email(text: str) -> str:
    """First address in the ticket, or a placeholder when none is present."""
    match = EMAIL_RE.search(text or "")
    return match.group(0) if match else "user@example.com"


def extract_amount(text: str) -> float:
    """First amount in the ticket. Missing or invalid text is 0.0."""
    match = AMOUNT_RE.search(text or "")
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:
        return 0.0


def reset_password(email: str) -> str:
    """Send a password reset for the given email."""
    address = (email or "").strip()
    if not address:
        result = "No email was provided, so no password reset was sent."
    else:
        # The process environment wins so tests and Compose can override .env.
        api_key = os.environ.get("RESEND_API_KEY", "").strip() or settings.resend_api_key.strip()
        if not api_key:
            result = "Password reset was not sent. RESEND_API_KEY is not set."
        else:
            # Resend requires a from address. RESEND_FROM_EMAIL overrides the sandbox sender.
            sender = (
                os.environ.get("RESEND_FROM_EMAIL", "").strip()
                or settings.resend_from_email.strip()
                or "OmniResolve <onboarding@resend.dev>"
            )
            try:
                resend.api_key = api_key
                resend.Emails.send(
                    {
                        "from": sender,
                        "to": [address],
                        "subject": "Reset your password",
                        "text": (
                            "We received a request to reset your password. "
                            "If you did not ask for this, you can ignore this email."
                        ),
                    }
                )
                result = f"Password reset email sent to {address}"
            except Exception as exc:
                result = f"Password reset email failed for {address}: {exc}"
    TOOL_LOG.append({"tool": "reset_password", "email": email, "result": result})
    return result


def post_refund(ticket_id: int, amount: float) -> str:
    """Post a refund against the ticket. Call only after staff approval."""
    result = f"Refund of {amount:.2f} posted for ticket {ticket_id}"
    TOOL_LOG.append(
        {
            "tool": "post_refund",
            "ticket_id": ticket_id,
            "amount": amount,
            "result": result,
        }
    )
    return result


def _search_similar(
    ticket_text: str,
    top_k: int = 3,
    exclude_ticket_id: int | None = None,
    company_id: int | None = None,
):
    """Look up similar tickets.

    Imported here on purpose. ``app.services`` loads ticket processing, and
    ticket processing loads this module, so a top-level import would cycle.
    """
    from app.services.qdrant_service import search_similar

    return search_similar(
        ticket_text,
        top_k=top_k,
        exclude_ticket_id=exclude_ticket_id,
        company_id=company_id,
    )


def _tool_message(name: str, args: str, result: str) -> AIMessage:
    """One AIMessage that records a tool call in the graph transcript."""
    return AIMessage(content=f"Tool call {name}({args}) -> {result}")


def knowledge_base_node(state: TicketState) -> dict:
    """Retrieve similar resolved tickets before diagnosis / billing."""
    try:
        hits = _search_similar(
            state.ticket_text,
            top_k=3,
            exclude_ticket_id=state.ticket_id,
            company_id=state.company_id,
        )
    except Exception:
        # A down vector store must not block diagnosis or billing.
        hits = []

    if not hits:
        context = ""
        notice = "Knowledge base retrieved 0 similar ticket(s)."
    else:
        parts = []
        for index, hit in enumerate(hits, start=1):
            ticket_id = hit.get("ticket_id")
            ticket_text = hit.get("ticket_text") or ""
            resolution = hit.get("resolution") or ""
            parts.append(
                f"{index}. Past ticket {ticket_id}: {ticket_text}\n"
                f"   Resolution: {resolution}"
            )
        context = "\n".join(parts)
        notice = f"Knowledge base retrieved {len(hits)} similar ticket(s)."
    return {
        "kb_context": context,
        "messages": [AIMessage(content=notice)],
    }


def triage_node(state: TicketState) -> dict:
    """Label the ticket LOGIN, PAYMENT, ACCOUNT, BUG, or OTHER."""
    labels = " | ".join(TRIAGE_CATEGORIES)
    prompt = (
        "Classify this support ticket into exactly one category.\n"
        "LOGIN = cannot sign in, password, 2FA, session.\n"
        "PAYMENT = checkout failed, card declined, payment method.\n"
        "ACCOUNT = profile, email change, settings, permissions.\n"
        "BUG = crash, error message, unexpected behavior.\n"
        "OTHER = anything else.\n"
        f"Reply with only one of: {labels}\n"
        f"Ticket: {state.ticket_text}"
    )
    result = llm.invoke(prompt)
    return {"category": parse_triage_category(result.content)}


def diagnosis_node(state: TicketState) -> dict:
    """Write a short root cause. A retry includes the last reflection."""
    prompt = (
        "Given this ticket and its category, explain the root cause in one or two sentences. "
        "Be specific about what failed and why.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Category: {state.category}"
    )
    if state.kb_context:
        prompt += (
            "\n\nSimilar past tickets and how they were resolved:\n"
            f"{state.kb_context}\n"
            "Use this context when it is relevant; do not copy it blindly."
        )
    if state.retry_count and state.reflection:
        prompt += (
            "\nThe previous diagnosis and action did not fix the issue. "
            "Revise the root cause.\n"
            f"Previous diagnosis: {state.diagnosis}\n"
            f"Failed action: {state.action_taken}\n"
            f"Reflection: {state.reflection}"
        )
    result = llm.invoke(prompt)
    return {"diagnosis": result.content.strip(), "action_ok": False}


PASSWORD_RESET_MINUTES = 15
# A customer can correct an unclear or wrong email this many times. The next miss escalates.
PASSWORD_REPLY_LIMIT = 3

# Phrases that stop a reset before anyone is asked to approve it.
_SUSPICIOUS_MARKERS = (
    "account locked",
    "account is locked",
    "locked out",
    "multiple recent attempts",
    "multiple attempts",
    "too many attempts",
    "many login attempts",
    "new device",
    "new ip",
    "unknown device",
    "unrecognized device",
)


def _utcnow() -> datetime:
    """Naive UTC. Tests replace this when they need a later clock."""
    return datetime.utcnow()


def looks_suspicious(text: str) -> bool:
    """True for a locked account, repeated attempts, or a new device or IP."""
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _SUSPICIOUS_MARKERS)


def needs_password_reset(state: TicketState) -> bool:
    """Login and password tickets use the reset flow. Other tickets do not."""
    if state.category == "LOGIN":
        return True
    text = (state.ticket_text or "").lower()
    return any(phrase in text for phrase in ("password", "log in", "login", "sign in"))


def answers_match_account_email(account_email: str, answers: str) -> bool:
    """Every address in the reply must be the email already stored on the ticket."""
    expected = (account_email or "").strip().lower()
    found = [item.lower() for item in EMAIL_RE.findall(answers or "")]
    return bool(expected) and bool(found) and all(item == expected for item in found)


def approval_expired(requested_at: str, *, minutes: int = PASSWORD_RESET_MINUTES) -> bool:
    """True when the staff window has passed, or the timestamp cannot be read."""
    raw = (requested_at or "").strip()
    if not raw:
        return True
    try:
        requested = datetime.fromisoformat(raw.replace("Z", ""))
    except ValueError:
        return True
    return _utcnow() > requested + timedelta(minutes=minutes)


def _answers_mismatch_context(state: TicketState) -> bool:
    """Ask the model when past context exists. No context means there is nothing to contradict."""
    if not (state.kb_context or "").strip():
        return False
    prompt = (
        "Compare the customer's answers with the account context. "
        "Reply MISMATCH if an answer contradicts the context. "
        "Reply MATCH if the answers fit, or if the context does not contain that fact.\n"
        f"Context:\n{state.kb_context}\n"
        f"Answers:\n{state.verification_answers}"
    )
    verdict = llm.invoke(prompt).content.strip().upper()
    return verdict.startswith("MISMATCH")


def password_block_reason(state: TicketState) -> str:
    """Why this reset must stop before anyone is asked, or an empty string."""
    if looks_suspicious(state.ticket_text) or looks_suspicious(state.verification_answers):
        return "This reset looks suspicious, so it was escalated without staff approval."
    if not (state.email or "").strip():
        return "No email is on this ticket, so the password reset was not sent."
    return ""


def _reply_emails(answers: str) -> list[str]:
    """Addresses in one reply, lowercased, in first-seen order."""
    found: list[str] = []
    for item in EMAIL_RE.findall(answers or ""):
        address = item.lower()
        if address not in found:
            found.append(address)
    return found


def _email_known_to_tenant(address: str, state: TicketState) -> bool:
    """True when this company or person already has the address on a user or a ticket."""
    from sqlalchemy import func

    from app.models.item import Item
    from app.models.user import User
    from app.services.ticket_processing import _ticket_db

    db = _ticket_db.get()
    if db is None:
        return False
    address = (address or "").strip().lower()
    if not address:
        return False
    users = db.query(User).filter(func.lower(User.email) == address)
    items = db.query(Item).filter(func.lower(Item.email) == address)
    if state.company_id is not None:
        users = users.filter(User.company_id == state.company_id)
        items = items.filter(Item.company_id == state.company_id)
    elif state.user_id is not None:
        users = users.filter(User.id == state.user_id)
        items = items.filter(Item.user_id == state.user_id)
    else:
        return False
    return users.first() is not None or items.first() is not None


def _reply_kind(state: TicketState) -> str:
    """match, unclear, unknown_email, or wrong_email."""
    expected = (state.email or "").strip().lower()
    found = _reply_emails(state.verification_answers)
    if not expected or not found:
        return "unclear"
    if answers_match_account_email(state.email, state.verification_answers):
        return "match"
    others = [item for item in found if item != expected]
    if any(_email_known_to_tenant(item, state) for item in others):
        return "wrong_email"
    return "unknown_email"


def _append_history(state: TicketState, line: str) -> str:
    prior = (state.verification_history or "").strip()
    if not prior:
        return line
    return f"{prior}\n{line}"


def _ask_again(state: TicketState, kind: str) -> str:
    """Ask the model for the next sentence. Keep the required fact if the model omits it."""
    instructions = {
        "unclear": (
            "The reply is unclear, off-topic, or not an answer. "
            "Say that it doesn't answer the question and ask again for the email on the account."
        ),
        "unknown_email": (
            "The email in the reply is not in our system. "
            "Say that the email is not in our system and ask for the correct one."
        ),
        "wrong_email": (
            "The email in the reply belongs to a different account. "
            "Say that the email does not match the account and ask for the correct one."
        ),
    }
    fallback = {
        "unclear": (
            "That doesn't answer the question — could you please tell me the email on the account?"
        ),
        "unknown_email": (
            "That email is not in our system. Could you please reply with the email on the account?"
        ),
        "wrong_email": (
            "That email does not match the account. Could you please reply with the correct one?"
        ),
    }
    required = {
        "unclear": "doesn't answer",
        "unknown_email": "not in our system",
        "wrong_email": "does not match",
    }
    prompt = (
        "You are still verifying a customer who cannot sign in. "
        "Write one or two short sentences in your own words. "
        f"{instructions[kind]} "
        "Do not reveal the account email. Do not send a reset email.\n"
        f"Questions you asked:\n{state.verification_questions}\n"
        f"Their reply:\n{state.verification_answers}"
    )
    text = llm.invoke(prompt).content.strip()
    if required[kind] not in text.lower():
        return fallback[kind]
    return text


def _password_escalation(
    reason: str,
    *,
    attempts: int | None = None,
    history: str | None = None,
) -> dict:
    """Stop the reset. No staff approval is offered."""
    payload = {
        "password_escalated": True,
        "password_reply_accepted": False,
        "password_reset_approved": False,
        "action_ok": False,
        "action_taken": parse_action("escalate password reset"),
        "messages": [AIMessage(content=reason)],
    }
    if attempts is not None:
        payload["verification_attempts"] = attempts
    if history is not None:
        payload["verification_history"] = history
    return payload


def password_questions_node(state: TicketState) -> dict:
    """Ask the model for identity questions, or escalate a suspicious request immediately."""
    if looks_suspicious(state.ticket_text) or not (state.email or "").strip():
        reason = password_block_reason(state)
        return {
            "password_escalated": True,
            "password_reset_approved": False,
            "action_ok": False,
            "action_taken": parse_action("escalate password reset"),
            "messages": [AIMessage(content=reason)],
        }
    prompt = (
        "You are helping a customer who cannot sign in. "
        "Write 2 to 4 short questions in your own words so we can tell they own the account. "
        "Use only the ticket and the context. Ask them to confirm the email on the account. "
        "If the context mentions an order, a last login, or a security question, ask about that too. "
        "Do not repeat these instructions. Do not send a reset email.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Email on the account: {state.email}\n"
        f"Context: {state.kb_context or 'none'}"
    )
    questions = llm.invoke(prompt).content.strip()
    return {
        "password_escalated": False,
        "password_reply_accepted": False,
        "verification_questions": questions,
        "verification_prompt": questions,
        "action_taken": parse_action("verify identity"),
        "messages": [AIMessage(content=questions)],
    }


def password_answer_node(state: TicketState) -> dict:
    """Pause until the customer answers the latest question."""
    message = (state.verification_prompt or state.verification_questions).strip()
    resumed = interrupt(
        {
            "type": "password_verification",
            "message": message,
            "ticket_id": state.ticket_id,
            "email": state.email,
        }
    )
    if isinstance(resumed, dict):
        answers = str(resumed.get("answers") or "").strip()
    else:
        answers = str(resumed or "").strip()
    return {"verification_answers": answers}


def password_review_node(state: TicketState) -> dict:
    """Accept a matching reply, ask again, or escalate with no approval."""
    reason = password_block_reason(state)
    if reason:
        return _password_escalation(reason)
    kind = _reply_kind(state)
    if kind == "match":
        if _answers_mismatch_context(state):
            return _password_escalation(
                "The answers do not match the account, so this reset was escalated."
            )
        requested = _utcnow().replace(microsecond=0)
        expires = (requested + timedelta(minutes=PASSWORD_RESET_MINUTES)).isoformat() + "Z"
        stamp = requested.isoformat() + "Z"
        history = _append_history(state, f"Customer: {state.verification_answers}")
        return {
            "password_escalated": False,
            "password_reply_accepted": True,
            "password_reset_requested_at": stamp,
            "verification_history": history,
            "action_taken": parse_action("reset password"),
            "messages": [
                AIMessage(
                    content=(
                        "Password reset is waiting for staff approval "
                        f"until {expires}.\n"
                        f"Questions: {state.verification_questions}\n"
                        f"Conversation:\n{history}"
                    )
                )
            ],
        }
    attempts = state.verification_attempts + 1
    history = _append_history(state, f"Customer: {state.verification_answers}")
    if attempts >= PASSWORD_REPLY_LIMIT:
        return _password_escalation(
            "The replies still do not verify the account, so this reset was escalated.",
            attempts=attempts,
            history=history,
        )
    followup = _ask_again(state, kind)
    history = f"{history}\nAssistant: {followup}"
    return {
        "password_escalated": False,
        "password_reply_accepted": False,
        "password_reset_approved": False,
        "verification_attempts": attempts,
        "verification_prompt": followup,
        "verification_history": history,
        "action_taken": parse_action("verify identity"),
        "action_ok": False,
        "messages": [AIMessage(content=followup)],
    }


def password_approval_node(state: TicketState) -> dict:
    """Pause for staff. A late or unverified decision does not send email."""
    decision = interrupt(
        {
            "type": "password_reset_approval",
            "question": "Approve this password reset?",
            "ticket_id": state.ticket_id,
            "email": state.email,
            "ticket_text": state.ticket_text,
            "verification_questions": state.verification_questions,
            "verification_answers": state.verification_answers,
            "verification_history": state.verification_history,
            "requested_at": state.password_reset_requested_at,
        }
    )
    if approval_expired(state.password_reset_requested_at):
        return {
            "password_reset_approved": False,
            "password_escalated": True,
            "action_ok": False,
            "messages": [
                AIMessage(content="Password reset approval expired after 15 minutes.")
            ],
        }
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    identity_verified = bool(decision.get("identity_verified")) if isinstance(decision, dict) else False
    if not approved or not identity_verified:
        return {
            "password_reset_approved": False,
            "password_escalated": True,
            "action_ok": False,
            "messages": [AIMessage(content="Password reset was not approved.")],
        }
    return {
        "password_reset_approved": True,
        "password_escalated": False,
        "messages": [
            AIMessage(content="Staff verified the customer and approved the password reset.")
        ],
    }


def password_send_node(state: TicketState) -> dict:
    """Send the reset email only after a verified staff approval."""
    if not state.password_reset_approved or state.password_escalated:
        return {
            "action_ok": False,
            "messages": [AIMessage(content="Password reset email was not sent.")],
        }
    result = reset_password(state.email)
    sent = result.startswith("Password reset email sent")
    return {
        "action_taken": parse_action("reset password"),
        "action_ok": sent,
        "tool_result": result,
        "messages": [_tool_message("reset_password", f"email={state.email!r}", result)],
    }


def action_taken_node(state: TicketState) -> dict:
    """Pick a short verb phrase. A password reset is not sent from this node."""
    prompt = (
        "Given this ticket, its category, and its diagnosis, decide the single best action to take. "
        "Reply with a short verb phrase (2-6 words). No sentence. No explanation. "
        "Examples: reset password, unlock account, file bug report.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Category: {state.category}\n"
        f"Diagnosis: {state.diagnosis}"
    )
    if state.retry_count and state.action_taken:
        prompt += (
            "\nDo not repeat the failed action; pick a different short verb phrase.\n"
            f"Failed action: {state.action_taken}\n"
            f"Reflection: {state.reflection}"
        )
    result = llm.invoke(prompt)
    return {
        "action_taken": parse_action(result.content),
        "action_ok": False,
        "tool_result": "",
        "messages": [],
    }


def reflection_node(state: TicketState) -> dict:
    """YES on the first line sets action_ok. Anything else asks for another try."""
    attempt = state.retry_count + 1
    prompt = (
        "Verify if this action actually fixes the issue. "
        "Reply YES or NO on the first line, then one short sentence.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Category: {state.category}\n"
        f"Diagnosis: {state.diagnosis}\n"
        f"Action: {state.action_taken}"
    )
    verdict = llm.invoke(prompt).content.strip()
    action_ok = verdict.upper().lstrip().startswith("YES")
    return {
        "action_ok": action_ok,
        "retry_count": attempt,
        "reflection": verdict,
        # Cap text matches MAX_REFLECTION_ATTEMPTS in agent.graph.
        "messages": [AIMessage(content=f"Attempt {attempt}/3: {verdict}")],
    }


def billing_node(state: TicketState) -> dict:
    """Propose a billing action and an amount. Does not post the refund."""
    prompt = (
        "Decide the best billing action for this ticket. "
        "Reply with a short verb phrase (2-6 words). No sentence. No explanation. "
        "Examples: issue refund, reverse duplicate charge, explain invoice.\n"
        f"Ticket: {state.ticket_text}\n"
        f"ticket_type: {state.ticket_type}\n"
    )
    result = llm.invoke(prompt)
    amount = extract_amount(state.ticket_text)
    action = parse_action(result.content)
    return {
        "action_taken": action,
        "refund_amount": amount,
        "messages": [
            AIMessage(
                content=(
                    f"Proposed billing action '{action}' for amount {amount:.2f}; "
                    "waiting for staff refund approval."
                )
            )
        ],
    }


def refund_approval_node(state: TicketState) -> dict:
    """Pause until a staff member approves or rejects the refund."""
    amount = (
        state.refund_amount
        if state.refund_amount is not None
        else extract_amount(state.ticket_text)
    )
    decision = interrupt(
        {
            "question": "Approve this refund?",
            "ticket_id": state.ticket_id,
            "amount": amount,
            "ticket_text": state.ticket_text,
            "proposed_action": state.action_taken,
        }
    )
    if isinstance(decision, dict):
        approved = bool(decision.get("approved"))
        amount = decision.get("amount") or amount
    else:
        approved = bool(decision)

    verdict = "approved" if approved else "rejected"
    return {
        "refund_approved": approved,
        "refund_amount": amount,
        "skip_billing": not approved,
        "messages": [AIMessage(content=f"Refund {verdict} by staff.")],
    }


def refund_node(state: TicketState) -> dict:
    """Post the approved refund and mark the action successful."""
    amount = (
        state.refund_amount
        if state.refund_amount is not None
        else extract_amount(state.ticket_text)
    )
    ticket_id = int(state.ticket_id or 0)
    result = post_refund(ticket_id, amount)
    return {
        "action_taken": parse_action("post refund"),
        "action_ok": True,
        "tool_result": result,
        "refund_amount": amount,
        "messages": [
            _tool_message(
                "post_refund",
                f"ticket_id={ticket_id}, amount={amount}",
                result,
            )
        ],
    }


def massages_node(state: TicketState) -> dict:
    """One-sentence close. Registered on the graph as messages_node."""
    prompt = (
        "Summarize what was done for this ticket. "
        "Reply with one short sentence.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Category: {state.category}\n"
        f"Diagnosis: {state.diagnosis}\n"
        f"Action: {state.action_taken}"
    )
    result = llm.invoke(prompt)
    return {"messages": [AIMessage(content=result.content.strip())]}
