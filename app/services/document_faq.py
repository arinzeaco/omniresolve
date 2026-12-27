"""Optional FAQ pairs for a processed PDF. The widget never calls this."""

import json
import logging

logger = logging.getLogger(__name__)


def generate_faq_pairs(chunks: list[dict]) -> list[dict]:
    """Ask the local model for a few question-answer pairs. Empty when it is down."""
    sample = "\n".join(
        f"[page {chunk['page']}] {chunk['text']}" for chunk in chunks[:8]
    )
    prompt = (
        "From the document excerpts, write up to 4 FAQ pairs a visitor might ask. "
        "Reply with a JSON array only. Each item has question, answer, and page. "
        "The answer must be copied from the excerpt, and page must be one of the page numbers shown.\n"
        f"{sample}"
    )
    try:
        from langchain_ollama import ChatOllama

        llm = ChatOllama(model="llama3.2:3b", temperature=0.0, timeout=20)
        content = llm.invoke(prompt).content
    except Exception as exc:
        logger.debug("FAQ generation skipped: %s", exc)
        return []
    return _parse_pairs(str(content), chunks)


def _parse_pairs(content: str, chunks: list[dict]) -> list[dict]:
    """Keep pairs whose page is one of the pages we sent."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.removeprefix("json").strip()
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(raw, list):
        return []
    pages = {chunk["page"] for chunk in chunks}
    pairs = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            continue
        if question and answer and page in pages:
            pairs.append({"question": question, "answer": answer, "page": page})
        if len(pairs) >= 4:
            break
    return pairs
