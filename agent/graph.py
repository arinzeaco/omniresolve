from langgraph.graph import StateGraph, START, END

from agent.nodes import (triage_node, diagnosis_node,
                   action_taken_node, massages_node, reflection_node,
                   billing_node, refund_node)
from agent.supervisor import supervisor_node
from agent.state import TicketState, TicketType

MAX_REFLECTION_ATTEMPTS = 3


def route_after_reflection(state: TicketState) -> str:
    if state.action_ok or state.retry_count >= MAX_REFLECTION_ATTEMPTS:
        return "done"
    return "re_diagnosis"

def route_from_supervisor(state: TicketState) -> str:
    if state.ticket_type == TicketType.BILLING:
        return "billing"
    return "triage"

builder = StateGraph(TicketState)
builder.add_node("supervisor", supervisor_node)
builder.add_node("triage", triage_node)
builder.add_node("diagnosis", diagnosis_node)
builder.add_node("action_taken", action_taken_node)
builder.add_node("reflection", reflection_node)


builder.add_node("billing", billing_node)
builder.add_node("refund", refund_node)

builder.add_node("messages_node", massages_node)

builder.add_edge(START, "supervisor")
builder.add_conditional_edges("supervisor", route_from_supervisor,
                              {"triage": "triage","billing":"billing"})
builder.add_edge("triage", "diagnosis")
builder.add_edge("diagnosis", "action_taken")
builder.add_edge("action_taken", "reflection")
builder.add_conditional_edges(
    "reflection",
    route_after_reflection,
    {"re_diagnosis": "diagnosis", "done": "messages_node"},
)

builder.add_edge("billing", "refund")
builder.add_edge("refund", "messages_node")

builder.add_edge("messages_node", END)



graph = builder.compile()

if __name__ == "__main__":
    result = graph.invoke({
        "ticket_text": "I Was debited twice"
    })
    print(result)
