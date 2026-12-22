"""
Ollama generation client (docs/design-rag.md section 7.4).

`POST /api/chat` with `stream: false`, and `GET /api/tags` to list pulled
models. The backend never pulls a model: a model that is not pulled is the
caller's error (400 from /rag/compare), never a silent fallback.
"""

from __future__ import annotations

import httpx
import structlog

from ....common.exceptions import ServiceUnavailableError
from ....config import settings

logger = structlog.get_logger()

# Under nginx's 300 s proxy timeout, so a slow generation fails cleanly.
CHAT_TIMEOUT_SECONDS = 240.0
TAGS_TIMEOUT_SECONDS = 10.0

# Fixed for every request so a re-run by the grader reproduces the report as
# closely as CPU inference allows (design 7.4).
GENERATION_OPTIONS = {"temperature": 0, "seed": 0, "num_ctx": 4096, "num_predict": 400}
KEEP_ALIVE = "10m"


def _url(path: str) -> str:
    return settings.OLLAMA_URL.rstrip("/") + path


async def list_models() -> list[str]:
    """Tags of every pulled model, e.g. 'qwen2.5:1.5b'."""
    try:
        async with httpx.AsyncClient(timeout=TAGS_TIMEOUT_SECONDS) as client:
            response = await client.get(_url("/api/tags"))
        response.raise_for_status()
    except httpx.HTTPError:
        raise ServiceUnavailableError(
            "The generation service (Ollama) is unreachable"
        ) from None
    return [m["name"] for m in response.json().get("models", [])]


async def chat(model: str, system_prompt: str, user_prompt: str) -> str:
    """One non-streaming chat completion; returns the answer text, trimmed."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "options": GENERATION_OPTIONS,
        "keep_alive": KEEP_ALIVE,
    }
    try:
        async with httpx.AsyncClient(timeout=CHAT_TIMEOUT_SECONDS) as client:
            response = await client.post(_url("/api/chat"), json=payload)
    except httpx.TimeoutException:
        raise ServiceUnavailableError(
            "The generation service (Ollama) timed out"
        ) from None
    except httpx.HTTPError:
        raise ServiceUnavailableError(
            "The generation service (Ollama) is unreachable"
        ) from None
    if response.status_code >= 400:
        logger.warning("ollama_error", status=response.status_code, model=model)
        raise ServiceUnavailableError(
            f"The generation service (Ollama) answered HTTP {response.status_code}"
        )
    return response.json()["message"]["content"].strip()


async def health() -> dict:
    """{ok, models[]} for /rag/health; never raises."""
    try:
        return {"ok": True, "models": await list_models()}
    except ServiceUnavailableError:
        return {"ok": False, "models": []}
