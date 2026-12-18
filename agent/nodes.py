"""Nodes for triage, billing, refund approval, and the knowledge base.

Tool calls are appended to TOOL_LOG and also returned as AIMessage text.
post_refund runs only from refund_node, after staff approval.
validate_email_node runs before diagnosis and billing and may ask for an email.
"""

import re

from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama
from langgraph.types import interrupt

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
    result = f"Password reset email sent to {email}"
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


def action_taken_node(state: TicketState) -> dict:
    """Pick a short verb phrase. Login and password actions call reset_password."""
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
    action = parse_action(result.content)
    messages: list[AIMessage] = []
    tool_result = ""
    lowered = action.lower()
    if state.category == "LOGIN" or "password" in lowered or "reset" in lowered:
        email = extract_email(state.ticket_text)
        tool_result = reset_password(email)
        messages.append(_tool_message("reset_password", f"email={email!r}", tool_result))
        action = parse_action("reset password")
    return {
        "action_taken": action,
        "action_ok": False,
        "tool_result": tool_result,
        "messages": messages,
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
