"""
Thin wrapper around `chromadb-client` (docs/design-rag.md sections 3 and 4.4).

The client library is synchronous, so every call runs in a worker thread
(`asyncio.to_thread`) to keep the event loop free. The client package version
must equal the `chromadb/chroma` server image tag.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import TypeVar
from urllib.parse import urlparse

import chromadb
import structlog
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection
from chromadb.config import Settings as ChromaSettings
from chromadb.errors import NotFoundError

from ....common.exceptions import ServiceUnavailableError
from ....config import settings

logger = structlog.get_logger()

T = TypeVar("T")

_client: ClientAPI | None = None
_client_lock = threading.Lock()


def _make_client() -> ClientAPI:
    url = urlparse(settings.CHROMA_URL)
    return chromadb.HttpClient(
        host=url.hostname or "chroma",
        port=url.port or 8000,
        ssl=url.scheme == "https",
        settings=ChromaSettings(anonymized_telemetry=False),
    )


def _get_client() -> ClientAPI:
    global _client
    with _client_lock:
        if _client is None:
            _client = _make_client()
        return _client


def _reset_client() -> None:
    global _client
    with _client_lock:
        _client = None


async def run(fn: Callable[[ClientAPI], T]) -> T:
    """
    Run `fn(client)` in a thread. Connection problems become a 503; the cached
    client is dropped so the next call reconnects. One retry, as for Infinity.
    """

    def call() -> T:
        return fn(_get_client())

    for attempt in (1, 2):
        try:
            return await asyncio.to_thread(call)
        except NotFoundError:
            raise
        except (ValueError, TypeError, KeyError):
            # Programming errors and bad arguments are not outages.
            raise
        except Exception as exc:
            _reset_client()
            if attempt == 2:
                logger.warning("chroma_unreachable", error=type(exc).__name__)
                raise ServiceUnavailableError(
                    "The vector store (ChromaDB) is unreachable"
                ) from None
    raise AssertionError("unreachable")


def get_or_create(client: ClientAPI, name: str) -> Collection:
    # Cosine distance, so similarity = 1 - distance (design 4.4). Vectors are
    # always computed by Infinity and passed in, so no embedding function.
    return client.get_or_create_collection(
        name=name,
        configuration={"hnsw": {"space": "cosine"}},
        embedding_function=None,
    )


def get_existing(client: ClientAPI, name: str) -> Collection | None:
    try:
        return client.get_collection(name=name, embedding_function=None)
    except NotFoundError:
        return None


async def heartbeat() -> bool:
    try:
        await run(lambda client: client.heartbeat())
        return True
    except ServiceUnavailableError:
        return False


def max_batch_size(client: ClientAPI) -> int:
    try:
        return int(client.get_max_batch_size())
    except Exception:
        return 1000
