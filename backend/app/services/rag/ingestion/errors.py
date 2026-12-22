"""Errors raised while fetching, parsing or chunking a source.

The message of an `IngestionError` is stored on the failed ingestion row and
shown to staff, so it must be safe to display (no secrets, no stack traces).
"""

from __future__ import annotations


class IngestionError(Exception):
    """A source could not be fetched, parsed or chunked."""


class UnsafeURLError(IngestionError):
    """A URL was rejected by the SSRF guard or the repository host allow-list."""
