"""Binds ingestion to the real Infinity and ChromaDB client modules."""

from __future__ import annotations

import importlib
from typing import Any

from ....common.exceptions import ServiceUnavailableError
from .ports import Backends

_INFINITY_MODULE = "app.services.rag.clients.infinity"
_STORE_MODULE = "app.services.rag.vector_store"


class _ModuleAdapter:
    """Exposes a module's async functions as the methods of a protocol."""

    def __init__(self, module: Any):
        self._module = module

    def __getattr__(self, name: str):
        return getattr(self._module, name)


def get_backends() -> Backends:
    """
    The embedding and vector-store backends, or a 503 if the RAG services are
    not installed in this build. Called per request so the board keeps working
    when they are absent.
    """
    try:
        infinity = importlib.import_module(_INFINITY_MODULE)
        store = importlib.import_module(_STORE_MODULE)
    except ImportError as exc:
        raise ServiceUnavailableError(
            "The embedding and vector-store services are not available"
        ) from exc
    return Backends(embedder=_ModuleAdapter(infinity), store=_ModuleAdapter(store))


def get_backends_optional() -> Backends | None:
    """Like `get_backends`, but None instead of a 503 (for read-only listings)."""
    try:
        return get_backends()
    except ServiceUnavailableError:
        return None
