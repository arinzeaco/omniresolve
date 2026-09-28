from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama

from agent.state import (
    TRIAGE_CATEGORIES,
    TicketState,
    parse_action,
    parse_triage_category,
)

llm = ChatOllama(model="llama3.2:3b", temperature=0.0)


def triage_node(state: TicketState) -> dict:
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
    prompt = (
        "Given this ticket and its category, explain the root cause in one or two sentences. "
        "Be specific about what failed and why.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Category: {state.category}"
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
    return {"action_taken": parse_action(result.content), "action_ok": False}

def massages_node(state: TicketState) -> dict:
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

def reflection_node(state: TicketState) -> dict:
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
        "messages": [AIMessage(content=f"Attempt {attempt}/3: {verdict}")],
    }

def billing_node(state: TicketState) -> dict:
    prompt = (
        "Decide the best billing action for this ticket. "
        "Reply with a short verb phrase (2-6 words). No sentence. No explanation. "
        "Examples: issue refund, reverse duplicate charge, explain invoice.\n"
        f"Ticket: {state.ticket_text}\n"
        f"ticket_type: {state.ticket_type}\n"
    )
    result = llm.invoke(prompt)
    return {"action_taken": parse_action(result.content)}

def refund_node(state: TicketState) -> dict:
    prompt = (
        "You are executing the billing decision. "
        "Reply with a short verb phrase (2-6 words) for the refund action. "
        "No sentence. No explanation. Do not reclassify the ticket.\n"
        f"Ticket: {state.ticket_text}\n"
        f"Billing decision: {state.action_taken}\n"
    )
    result = llm.invoke(prompt)
    return {
        "action_taken": parse_action(result.content),
        "action_ok": True,
    }
