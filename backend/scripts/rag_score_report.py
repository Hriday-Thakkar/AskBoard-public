"""
Retrieval score report for choosing the similarity threshold
(docs/design-rag.md section 14.3).

For every question in a tuning file and every profile, prints the top-k
similarity scores and whether the expected source was retrieved, then a sweep
of candidate thresholds. Retrieval only: nothing is generated or written.

Run inside the backend container (eval/ is not mounted there, so pipe the
questions in):

    docker compose exec -T backend python -m scripts.rag_score_report \\
        --course 1 --profiles sliding-window type-tailored \\
        < eval/tuning_questions.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from app.config import settings
from app.services.rag.pipeline import load_profile
from app.services.rag.retrieval import retrieve

THRESHOLDS = [round(0.25 + 0.05 * i, 2) for i in range(12)]  # 0.25 .. 0.80


def hit(expected: str | None, chunks) -> bool:
    return bool(expected) and any(expected in c.source_url for c in chunks)


async def scores_for(
    course_id: int, profile_name: str, questions: list[dict]
) -> list[dict]:
    profile = await load_profile(course_id, profile_name)
    rows = []
    for q in questions:
        found = await retrieve(
            course_id=course_id,
            profile=profile_name,
            embedding_model=profile.embedding_model,
            query_instruction=profile.query_instruction,
            question=q["question"],
            threshold=0.0,
            top_k=settings.RAG_TOP_K,
        )
        rows.append({**q, "hits": found.kept})
    return rows


def print_profile(name: str, in_rows: list[dict], out_rows: list[dict]) -> None:
    print(f"\n## Profile `{name}`\n")
    print("| id | kind | top scores | expected source in top-k |")
    print("|---|---|---|---|")
    for kind, rows in (("in", in_rows), ("out", out_rows)):
        for r in rows:
            scores = ", ".join(f"{h.similarity_score:.3f}" for h in r["hits"])
            found = (
                "yes"
                if hit(r.get("expected_source"), r["hits"])
                else ("-" if kind == "out" else "no")
            )
            print(f"| {r['id']} | {kind} | {scores} | {found} |")

    print(
        "\n| threshold | in-scope answered | in-scope with expected source kept | out-of-scope left alone |"
    )
    print("|---|---|---|---|")
    for t in THRESHOLDS:
        answered = sum(
            1 for r in in_rows if r["hits"] and r["hits"][0].similarity_score >= t
        )
        kept_hit = sum(
            1
            for r in in_rows
            if hit(
                r["expected_source"], [h for h in r["hits"] if h.similarity_score >= t]
            )
        )
        rejected = sum(
            1 for r in out_rows if not r["hits"] or r["hits"][0].similarity_score < t
        )
        print(
            f"| {t:.2f} | {answered}/{len(in_rows)} | {kept_hit}/{len(in_rows)} | {rejected}/{len(out_rows)} |"
        )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--course", type=int, required=True)
    parser.add_argument("--profiles", nargs="+", default=[settings.RAG_DEFAULT_PROFILE])
    args = parser.parse_args()

    data = json.load(sys.stdin)
    print(f"# Retrieval score report (course {args.course}, top-{settings.RAG_TOP_K})")
    for name in args.profiles:
        in_rows = await scores_for(args.course, name, data["in_scope"])
        out_rows = await scores_for(args.course, name, data["out_of_scope"])
        print_profile(name, in_rows, out_rows)


if __name__ == "__main__":
    asyncio.run(main())
