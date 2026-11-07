"""First node: label the ticket BILLING or TRIAGE."""

from agent.nodes import llm
from agent.state import TICKET_TYPES, TicketState, parse_ticket_type


def supervisor_node(state: TicketState) -> dict:
    """Ask the model for one label. Unrecognized text becomes TRIAGE."""
    labels = " | ".join(TICKET_TYPES)
    prompt = (
        "Classify the ticket as exactly one label.\n"
        "BILLING = charges, refunds, invoices, duplicate debit, payments.\n"
        "TRIAGE = login, password, email, app, access, bugs, account.\n"
        f"Reply with only one of: {labels}\n"
        f"Ticket: {state.ticket_text}"
    )
    verdict = llm.invoke(prompt).content
    return {"ticket_type": parse_ticket_type(verdict)}
