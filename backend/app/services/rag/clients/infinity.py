"""
Infinity embedding client (docs/design-rag.md sections 3 and 7.2).

Infinity serves an OpenAI-style API: `POST /embeddings {model, input}` and
`GET /models`. Every model an ingestion profile names must be in the server's
INFINITY_MODELS list; this client never asks it to load anything.
"""

from __future__ import annotations

import httpx
import structlog

from ....common.exceptions import ServiceUnavailableError
from ....config import settings

logger = structlog.get_logger()


async def _request(method: str, path: str, json: dict | None = None) -> dict:
    """One request, retried once on a connection error (design 7.4)."""
    url = settings.INFINITY_URL.rstrip("/") + path
    for attempt in (1, 2):
        try:
            async with httpx.AsyncClient(
                timeout=settings.INFINITY_TIMEOUT_SECONDS
            ) as client:
                response = await client.request(method, url, json=json)
            break
        except httpx.ConnectError:
            if attempt == 2:
                raise ServiceUnavailableError(
                    "The embedding service (Infinity) is unreachable"
                ) from None
        except httpx.TimeoutException:
            raise ServiceUnavailableError(
                "The embedding service (Infinity) timed out"
            ) from None
    if response.status_code >= 400:
        logger.warning("infinity_error", status=response.status_code, path=path)
        raise ServiceUnavailableError(
            f"The embedding service (Infinity) answered HTTP {response.status_code}"
        )
    return response.json()


async def list_models() -> list[str]:
    """Model ids Infinity currently serves."""
    body = await _request("GET", "/models")
    return [m["id"] for m in body.get("data", [])]


async def embed_documents(model: str, texts: list[str]) -> list[list[float]]:
    """Embed document texts as they are (no query instruction)."""
    if not texts:
        return []
    body = await _request("POST", "/embeddings", {"model": model, "input": texts})
    data = sorted(body["data"], key=lambda item: item["index"])
    if len(data) != len(texts):
        raise ServiceUnavailableError(
            "The embedding service returned a different number of vectors than texts"
        )
    return [item["embedding"] for item in data]


async def embed_query(model: str, text: str, instruction: str | None) -> list[float]:
    """
    Embed a question. Asymmetric models (gte-Qwen2, BGE) expect an instruction
    prefix on queries only; the profile stores it (design 7.3).
    """
    query = f"{instruction}{text}" if instruction else text
    return (await embed_documents(model, [query]))[0]


async def health() -> dict:
    """{ok, models[]} for /rag/health; never raises."""
    try:
        return {"ok": True, "models": await list_models()}
    except ServiceUnavailableError:
        return {"ok": False, "models": []}
