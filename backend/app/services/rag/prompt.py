"""
Prompt construction (docs/design-rag.md section 7.5).

Retrieved chunks are wrapped in one tag per chunk, named after the chunk's
resource type, inside a <context> block; the question follows in <question>.
`&` and `<` are escaped in chunk text, attribute values and the question, so
neither retrieved content nor a student's question can close a tag or open a
fake one. The system prompt (the guardrail) is sent separately, as the system
message.
"""

from __future__ import annotations

from .types import RetrievedChunk

MAX_CHUNK_CHARS = 1500
MAX_QUESTION_CHARS = 2000


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def escape_attr(value: str) -> str:
    return escape(value).replace('"', "&quot;").replace("\n", " ")


def _attributes(chunk: RetrievedChunk) -> str:
    m = chunk.metadata
    attrs = [("source", chunk.source_url)]
    if m.get("section"):
        attrs.append(("section", str(m["section"])))
    line_start, line_end = int(m.get("line_start", -1)), int(m.get("line_end", -1))
    if line_start > 0:
        attrs.append(("lines", f"{line_start}-{line_end}"))
    page, page_end = int(m.get("page", -1)), int(m.get("page_end", -1))
    if page > 0:
        attrs.append(("page", f"{page}-{page_end}" if page_end > page else str(page)))
    return " ".join(f'{key}="{escape_attr(value)}"' for key, value in attrs)


def _tag_name(chunk: RetrievedChunk) -> str:
    # Chunk types are a fixed set of identifiers; anything else is not trusted.
    name = chunk.resource_type
    return name if name.replace("_", "").isalnum() else "source"


def build_user_prompt(question: str, chunks: list[RetrievedChunk]) -> str:
    parts = ["<context>"]
    for chunk in chunks:
        tag = _tag_name(chunk)
        text = chunk.text.strip()[:MAX_CHUNK_CHARS]
        parts.append(f"<{tag} {_attributes(chunk)}>\n{escape(text)}\n</{tag}>")
    parts.append("</context>")
    parts.append(
        f"<question>{escape(question.strip()[:MAX_QUESTION_CHARS])}</question>"
    )
    return "\n".join(parts)
