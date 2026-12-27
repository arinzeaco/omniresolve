"""Compiled ticket graph: email check, supervisor, knowledge base, then triage or billing.

Rejected refunds set skip_billing and re-enter at diagnosis.
A login or password ticket asks the model for identity questions, then waits for staff.
Reflection may retry diagnosis, then the graph ends.
"""

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import StateGraph, START, END

from app.core.config import settings

from agent.nodes import (
    triage_node,
    diagnosis_node,
    action_taken_node,
    massages_node,
    reflection_node,
    billing_node,
    refund_node,
    knowledge_base_node,
    refund_approval_node,
    validate_email_node,
    needs_password_reset,
    password_questions_node,
    password_answer_node,
    password_review_node,
    password_approval_node,
    password_send_node,
)
from agent.supervisor import supervisor_node
from agent.state import TicketState, TicketType

# Keep in step with the "Attempt n/3" text in reflection_node.
MAX_REFLECTION_ATTEMPTS = 3


def route_after_reflection(state: TicketState) -> str:
    """Leave the loop when the action works or the retry cap is hit."""
    if state.action_ok or state.retry_count >= MAX_REFLECTION_ATTEMPTS:
        return "done"
    return "re_diagnosis"


def route_from_supervisor(state: TicketState) -> str:
    """Send billing to the refund path unless this run already rejected one."""
    if state.skip_billing:
        return "diagnosis"
    if state.ticket_type == TicketType.BILLING:
        return "billing"
    return "triage"


def route_after_approval(state: TicketState) -> str:
    """Post the refund only after staff approval. Rejection goes to diagnosis."""
    if state.refund_approved:
        return "refund"
    return "diagnosis"


def route_after_action(state: TicketState) -> str:
    """Login and password tickets leave the normal diagnosis loop for a reset."""
    if needs_password_reset(state):
        return "password_questions"
    return "reflection"


def route_after_password_questions(state: TicketState) -> str:
    """A suspicious request never reaches the customer or the staff pause."""
    if state.password_escalated:
        return "escalated"
    return "ask"


def route_after_password_review(state: TicketState) -> str:
    """A matching reply opens staff approval. Anything weaker asks again."""
    if state.password_escalated:
        return "escalated"
    if state.password_reply_accepted:
        return "approve"
    return "retry"


def route_after_password_approval(state: TicketState) -> str:
    """Send the email only after a verified, unexpired approval."""
    if state.password_reset_approved and not state.password_escalated:
        return "send"
    return "stop"


builder = StateGraph(TicketState)
builder.add_node("validate_email", validate_email_node)
builder.add_node("supervisor", supervisor_node)
builder.add_node("knowledge_base", knowledge_base_node)
builder.add_node("triage", triage_node)
builder.add_node("diagnosis", diagnosis_node)
builder.add_node("action_taken", action_taken_node)
builder.add_node("reflection", reflection_node)


builder.add_node("billing", billing_node)
builder.add_node("refund_approval", refund_approval_node)
builder.add_node("refund", refund_node)
builder.add_node("password_questions", password_questions_node)
builder.add_node("password_answer", password_answer_node)
builder.add_node("password_review", password_review_node)
builder.add_node("password_approval", password_approval_node)
builder.add_node("password_send", password_send_node)

builder.add_node("messages_node", massages_node)

# Missing email pauses here, before diagnosis or billing.
builder.add_edge(START, "validate_email")
builder.add_edge("validate_email", "supervisor")
# Similar tickets are retrieved before the billing / triage split.
builder.add_edge("supervisor", "knowledge_base")
builder.add_conditional_edges(
    "knowledge_base",
    route_from_supervisor,
    {"triage": "triage", "billing": "billing", "diagnosis": "diagnosis"},
)
builder.add_edge("triage", "diagnosis")
builder.add_edge("diagnosis", "action_taken")
builder.add_conditional_edges(
    "action_taken",
    route_after_action,
    {"password_questions": "password_questions", "reflection": "reflection"},
)
builder.add_conditional_edges(
    "reflection",
    route_after_reflection,
    {"re_diagnosis": "diagnosis", "done": "messages_node"},
)

builder.add_conditional_edges(
    "password_questions",
    route_after_password_questions,
    {"ask": "password_answer", "escalated": "messages_node"},
)
builder.add_edge("password_answer", "password_review")
builder.add_conditional_edges(
    "password_review",
    route_after_password_review,
    {
        "approve": "password_approval",
        "escalated": "messages_node",
        "retry": "password_answer",
    },
)
builder.add_conditional_edges(
    "password_approval",
    route_after_password_approval,
    {"send": "password_send", "stop": "messages_node"},
)
builder.add_edge("password_send", "messages_node")

builder.add_edge("billing", "refund_approval")
builder.add_conditional_edges(
    "refund_approval",
    route_after_approval,
    {"refund": "refund", "diagnosis": "diagnosis"},
)
builder.add_edge("refund", "messages_node")

builder.add_edge("messages_node", END)



# from_conn_string is a context manager. Hold it so the connection stays open.
_checkpointer = PostgresSaver.from_conn_string(settings.database_url)
checkpointer = _checkpointer.__enter__()
checkpointer.setup()
# Checkpoints live in Postgres. thread_id is the ticket id so approval can resume.
graph = builder.compile(checkpointer=checkpointer)

if __name__ == "__main__":
    # Local smoke run. A billing ticket pauses on the refund interrupt.
    result = graph.invoke(
        {"ticket_text": "I Was debited twice", "email": "ada@example.com"},
        {"configurable": {"thread_id": "cli-1"}},
    )
    print(result)
