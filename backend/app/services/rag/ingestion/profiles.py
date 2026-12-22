"""
Ingestion profiles: named, immutable (embedding model + chunking) configurations
(docs/design-rag.md sections 7.3 and 8.2).

A profile is created the first time its name is used, from a preset. After that
its settings never change, so a collection can never hold chunks made under two
configurations.
"""

from __future__ import annotations

import copy

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ....common.exceptions import (
    ConflictError,
    ServiceUnavailableError,
    UnprocessableError,
)
from ....models.rag import RagIngestionProfile
from ....schemas.rag_ingestion import IngestRequest
from ..types import PROFILE_NAME_PATTERN
from .chunkers.fallback import validate_chunking_config
from .ports import Embedder

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

_SLIDING = {"strategy": "sliding_window", "chunk_size": 160, "chunk_overlap": 40}

PRESETS: dict[str, dict] = {
    # The baseline: one naive fixed-size sliding window for every resource type.
    "sliding-window": {
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "chunking": {
            "syllabus": dict(_SLIDING),
            "schedule": dict(_SLIDING),
            "repo_markdown": dict(_SLIDING),
            "repo_pdf": dict(_SLIDING),
            "historical_qa": None,
        },
    },
    # Starting hypotheses for the type-tailored comparison (see design section 8.2).
    "type-tailored": {
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "chunking": {
            # prose pages: group sentences by topic, window anything still too long
            "syllabus": {
                "strategy": "semantic",
                "similarity_threshold": 0.5,
                "max_chunk_size": 180,
                "fallback_overlap": 30,
            },
            # one event per entry: tight windows keep a date with its event
            "schedule": {
                "strategy": "sliding_window",
                "chunk_size": 120,
                "chunk_overlap": 30,
            },
            # long requirement lists and tables: bigger window, more overlap
            "repo_markdown": {
                "strategy": "sliding_window",
                "chunk_size": 180,
                "chunk_overlap": 60,
            },
            # fragmentary slide text: group lines by topic, spans may cross pages
            "repo_pdf": {
                "strategy": "semantic",
                "similarity_threshold": 0.45,
                "max_chunk_size": 180,
                "fallback_overlap": 30,
            },
            "historical_qa": None,
        },
    },
}

# Some embedding models are asymmetric: queries need an instruction prefix and
# documents do not. The prefix is a property of the model, so it is stored on the
# profile. MiniLM needs none. These strings come from the models' cards and must
# be re-checked against the current cards before use.
QUERY_INSTRUCTIONS: dict[str, str] = {
    "Alibaba-NLP/gte-Qwen2-1.5B-instruct": (
        "Instruct: Given a web search query, retrieve relevant passages that answer the query\n"
        "Query: "
    ),
    "BAAI/bge-small-en-v1.5": "Represent this sentence for searching relevant passages: ",
}


def validate_presets() -> None:
    """Raise ValueError if a built-in preset is malformed (checked by the tests)."""
    for name, preset in PRESETS.items():
        try:
            validate_chunking_config(preset["chunking"])
        except ValueError as exc:
            raise ValueError(f"preset {name!r}: {exc}") from exc


def collection_name(course_id: int, profile: str) -> str:
    """The ChromaDB collection holding a profile's chunks."""
    return f"c{course_id}__{profile}"


async def get_profile(
    db: AsyncSession, course_id: int, name: str
) -> RagIngestionProfile | None:
    result = await db.execute(
        select(RagIngestionProfile).where(
            RagIngestionProfile.course_id == course_id, RagIngestionProfile.name == name
        )
    )
    return result.scalar_one_or_none()


async def resolve_profile(
    db: AsyncSession, course_id: int, request: IngestRequest, embedder: Embedder
) -> tuple[RagIngestionProfile, bool]:
    """
    Return the profile named in `request`, creating it from a preset if it does
    not exist. The bool is True when it was just created.
    """
    if not PROFILE_NAME_PATTERN.match(request.profile):
        raise UnprocessableError(
            "Profile names are 2-31 characters of lowercase letters, digits and hyphens, "
            "and must start and end with a letter or digit"
        )

    existing = await get_profile(db, course_id, request.profile)
    if existing is not None:
        _check_matches_stored(existing, request)
        return existing, False

    if request.preset is None:
        raise UnprocessableError(
            f"Profile {request.profile!r} does not exist yet; choose a preset to create it "
            f"({', '.join(PRESETS)})"
        )
    preset = PRESETS[request.preset]
    model = request.embedding_model or preset["embedding_model"]

    try:
        served = await embedder.list_models()
    except ServiceUnavailableError:
        raise
    except Exception as exc:  # the embedding service is down or answered nonsense
        raise ServiceUnavailableError(
            "The embedding service could not be reached"
        ) from exc
    if model not in served:
        raise UnprocessableError(
            f"The embedding service does not serve {model!r}; it serves: {', '.join(served) or 'nothing'}"
        )

    instruction = (
        request.query_instruction
        if request.query_instruction is not None
        else QUERY_INSTRUCTIONS.get(model)
    )
    profile = RagIngestionProfile(
        course_id=course_id,
        name=request.profile,
        embedding_model=model,
        query_instruction=instruction,
        chunking=copy.deepcopy(preset["chunking"]),
    )
    db.add(profile)
    await db.flush()
    return profile, True


def _check_matches_stored(profile: RagIngestionProfile, request: IngestRequest) -> None:
    """A profile is immutable: config fields in a request must agree with it."""
    mismatches = []
    if (
        request.preset is not None
        and PRESETS[request.preset]["chunking"] != profile.chunking
    ):
        mismatches.append(f"preset {request.preset!r}")
    if (
        request.embedding_model is not None
        and request.embedding_model != profile.embedding_model
    ):
        mismatches.append(f"embedding model {request.embedding_model!r}")
    if request.query_instruction is not None and request.query_instruction != (
        profile.query_instruction
    ):
        mismatches.append("query instruction")
    if mismatches:
        raise ConflictError(
            f"Profile {profile.name!r} already exists with different settings "
            f"({', '.join(mismatches)}). Profiles cannot be changed: use a new profile name."
        )
