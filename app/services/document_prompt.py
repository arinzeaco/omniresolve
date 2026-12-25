"""Prompt that answers a visitor from retrieved document excerpts only."""

INSTRUCTION = (
    "You answer a visitor using only the document excerpts below. "
    "If the excerpts do not contain the answer, say you could not find it in the documents. "
    "Do not use outside knowledge. Reply in one or two short sentences."
)


def build_document_prompt(question: str, excerpts: str) -> str:
    """The full prompt: the instruction, the visitor question, and the excerpts."""
    return (
        f"{INSTRUCTION}\n\n"
        f"Question: {question.strip()}\n\n"
        f"Excerpts:\n{excerpts.strip()}"
    )


def compose_excerpt_answer(question: str, excerpt: str) -> str | None:
    """Ask the local model to answer from one excerpt. A failure stays None."""
    prompt = build_document_prompt(question, excerpt)
    try:
        from langchain_ollama import ChatOllama

        llm = ChatOllama(model="llama3.2:3b", temperature=0.0, timeout=20)
        text = str(llm.invoke(prompt).content or "").strip()
    except Exception:
        return None
    return text or None
