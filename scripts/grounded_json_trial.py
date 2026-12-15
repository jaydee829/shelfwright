"""Operator trial (live: calls paid Gemini and Hardcover APIs; operator-run, never CI) for GH #193.

Compares three ways of asking the grounded scouts for JSON, on real catalog rows:

* ``prompt_json``: today's DirectKnowledgeScout / LLMTropeScout prompt text, sent with
  ``generate_with_grounding`` (JSON asked for in prose, search offered).
* ``schema_search``: the same task text without the JSON-format lines, sent with
  ``generate_json`` (enforced response schema plus Google Search).
* ``schema_exact_search``: ``schema_search`` with a first line naming the search to run.

Audiobook answers are compared with the stored edition narrators and audio length (and with
Hardcover's answer); trope answers with the work's approved tropes. Read-only on the
database: ``SET TRANSACTION READ ONLY`` is the first statement, only catalog columns are
selected, and the connection is closed before any model call. ``record_llm_call`` is replaced
in memory, so no usage row is written; calls and tokens are counted instead.

    python scripts/grounded_json_trial.py --dry-run
    python scripts/grounded_json_trial.py --editions 20 --works 10 --seed 193 --out report.json
    python scripts/grounded_json_trial.py --variants schema_search --seed 193 --out report.json

DATABASE_URL, GEMINI_API_KEY and HARDCOVER_API_KEY come from the environment; only the
database host and port are printed.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Connection, make_url

from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.db.models import (
    TROPE_APPROVED,
    Author,
    Edition,
    Narrator,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
    edition_narrators,
)
from agentic_librarian.etl.tag_cleaning import clean_trope_name
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts.grounded_llm import GeminiGroundedLLM
from agentic_librarian.scouts.metadata_scout import HardcoverScout
from agentic_librarian.scouts.record_guard import person_key
from agentic_librarian.scouts.schemas import AudiobookFacts, TropeList

VARIANTS = ("prompt_json", "schema_search", "schema_exact_search")
PAUSE_SECONDS = 1.0
AGREEING_NARRATOR_VERDICTS = ("exact", "subset", "superset")
SCORED_NARRATOR_VERDICTS = (*AGREEING_NARRATOR_VERDICTS, "overlap", "disjoint")


# --- selection (read-only) ---


def set_read_only(conn: Any) -> None:
    # Must be the first statement of the transaction for Postgres to honour it.
    conn.execute(text("SET TRANSACTION READ ONLY"))


def audiobook_editions(conn: Any) -> list[dict[str, Any]]:
    has_narrators = select(edition_narrators.c.edition_id).where(edition_narrators.c.edition_id == Edition.id).exists()
    rows = conn.execute(
        select(Edition.id, Edition.work_id, Edition.audio_minutes, Work.title, has_narrators.label("has_narrators"))
        .join(Work, Work.id == Edition.work_id)
        .where(Edition.format.ilike("%audio%"))
        .order_by(Edition.id)
    ).all()
    return [
        {
            "edition_id": r.id,
            "work_id": r.work_id,
            "title": r.title,
            "stored_audio_minutes": r.audio_minutes,
            "has_narrators": bool(r.has_narrators),
        }
        for r in rows
    ]


def sample_work_rows(conn: Any) -> list[dict[str, Any]]:
    """Works that have at least one approved trope (so there is something to compare with)."""
    has_tropes = (
        select(WorkTrope.work_id)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id == Work.id, Trope.status == TROPE_APPROVED)
        .exists()
    )
    rows = conn.execute(select(Work.id, Work.title).where(has_tropes).order_by(Work.id)).all()
    return [{"work_id": r.id, "title": r.title} for r in rows]


def choose_editions(editions: list[dict[str, Any]], seed: int, limit: int) -> list[dict[str, Any]]:
    """Every edition with a gap first (missing narrators or length), then a seeded random fill."""
    gaps = [e for e in editions if not e["has_narrators"] or e["stored_audio_minutes"] is None]
    chosen = gaps[:limit]
    rest = [e for e in editions if e not in chosen]
    room = max(0, limit - len(chosen))
    chosen += random.Random(seed).sample(rest, min(room, len(rest)))
    return chosen


def choose_works(works: list[dict[str, Any]], seed: int, limit: int) -> list[dict[str, Any]]:
    return random.Random(seed).sample(works, min(limit, len(works)))


def load_authors(conn: Any, work_ids: list) -> dict:
    authors: dict = {}
    for work_id, name in conn.execute(
        select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(work_ids), WorkContributor.role == "Author")
        .order_by(WorkContributor.work_id, Author.name)
    ):
        authors.setdefault(work_id, []).append(name)
    return authors


def load_stored_narrators(conn: Any, edition_ids: list) -> dict:
    narrators: dict = {}
    for edition_id, name in conn.execute(
        select(edition_narrators.c.edition_id, Narrator.name)
        .join(Narrator, Narrator.id == edition_narrators.c.narrator_id)
        .where(edition_narrators.c.edition_id.in_(edition_ids))
        .order_by(Narrator.name)
    ):
        narrators.setdefault(edition_id, []).append(name)
    return narrators


def load_stored_tropes(conn: Any, work_ids: list) -> dict:
    tropes: dict = {}
    for work_id, name in conn.execute(
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(work_ids), Trope.status == TROPE_APPROVED)
        .order_by(WorkTrope.work_id, Trope.name)
    ):
        tropes.setdefault(work_id, []).append(name)
    return tropes


def select_items(url: str, n_editions: int, n_works: int, seed: int) -> list[dict[str, Any]]:
    connect_args = {"sslmode": os.environ["DB_SSL_MODE"]} if os.getenv("DB_SSL_MODE") else {}
    engine = create_engine(url, connect_args=connect_args)
    conn: Connection = engine.connect()
    try:
        set_read_only(conn)
        editions = choose_editions(audiobook_editions(conn), seed, n_editions)
        works = choose_works(sample_work_rows(conn), seed, n_works)
        authors = load_authors(conn, list({i["work_id"] for i in (*editions, *works)}))
        narrators = load_stored_narrators(conn, [e["edition_id"] for e in editions])
        tropes = load_stored_tropes(conn, [w["work_id"] for w in works])
    finally:
        conn.rollback()
        conn.close()
        engine.dispose()
    items: list[dict[str, Any]] = []
    for e in editions:
        names = authors.get(e["work_id"], [])
        items.append(
            {
                "kind": "audiobook",
                "title": e["title"],
                "author": names[0] if names else None,
                "edition_id": e["edition_id"],
                "stored_audio_minutes": e["stored_audio_minutes"],
                "stored_narrators": narrators.get(e["edition_id"], []),
            }
        )
    for w in works:
        names = authors.get(w["work_id"], [])
        items.append(
            {
                "kind": "trope",
                "title": w["title"],
                "author": names[0] if names else None,
                "work_id": w["work_id"],
                "stored_tropes": tropes.get(w["work_id"], []),
            }
        )
    return items


# --- prompts ---


def build_prompt(variant: str, kind: str, title: str, author: str) -> str:
    """`prompt_json` is today's scout prompt text verbatim (metadata_scout.py); the schema
    variants keep the task text and drop the JSON-format lines."""
    if kind == "audiobook":
        if variant == "prompt_json":
            return f"""
        Find the official audiobook duration and narrators for:
        Title: {title}
        Author: {author}

        Return ONLY a raw JSON object with:
        - title (string)
        - narrators (list of strings)
        - audio_minutes (int)

        CRITICAL: Use the provided search results to verify these facts.
        If the information is not definitively found, return an empty object {{}}.
        DO NOT guess or provide info from your internal memory if it is not verified by search.
        """
        body = f"""
        Find the official audiobook duration and narrators for:
        Title: {title}
        Author: {author}

        CRITICAL: Use the provided search results to verify these facts.
        If the information is not definitively found, leave the fields empty.
        DO NOT guess or provide info from your internal memory if it is not verified by search.
        """
        search = f'"{title} {author} audiobook narrator length"'
    else:
        if variant == "prompt_json":
            return f"""
        Identify the top 5-10 literary tropes, narrative patterns, or character archetypes for the book:
        Title: {title}
        Author: {author}

        For each trope, provide:
        - trope_name: (standard name, e.g., 'The Chosen One', 'Found Family')
        - description: (general definition of the trope)
        - relevance_score: (float 0.0-1.0 indicating how central it is to this specific book)
        - justification: (how this trope manifests in this specific book)

        CRITICAL: Focus on narrative devices and archetypes. Avoid broad genres (Fantasy, Sci-Fi) or simple moods.
        If you cannot verify that this book actually exists, return {{"tropes": []}}.
        Return ONLY a raw JSON object with a 'tropes' key containing a list of these trope objects.
        """
        body = f"""
        Identify the top 5-10 literary tropes, narrative patterns, or character archetypes for the book:
        Title: {title}
        Author: {author}

        For each trope, provide:
        - trope_name: (standard name, e.g., 'The Chosen One', 'Found Family')
        - description: (general definition of the trope)
        - relevance_score: (float 0.0-1.0 indicating how central it is to this specific book)
        - justification: (how this trope manifests in this specific book)

        CRITICAL: Focus on narrative devices and archetypes. Avoid broad genres (Fantasy, Sci-Fi) or simple moods.
        If you cannot verify that this book actually exists, return an empty list of tropes.
        """
        search = f'"{title} {author} tropes themes"'
    if variant == "schema_exact_search":
        return f"First run this exact Google search: {search}\n{body}"
    return body


# --- comparison ---


def _names_match(a: object, b: object) -> bool:
    ka, kb = person_key(a), person_key(b)
    if isinstance(ka, frozenset) and isinstance(kb, frozenset) and ka and kb:
        # "Dennis Taylor" / "Dennis E. Taylor": one name's words inside the other's.
        return ka <= kb or kb <= ka
    return ka == kb


def narrator_verdict(stored: list[str], found: list[str]) -> str:
    """`subset`: only some stored narrators found; `superset`: all found and more; `new`: nothing
    stored and the source has names; `missing`: the source has none."""
    if not found:
        return "missing"
    if not stored:
        return "new"
    stored_hit = [any(_names_match(s, f) for f in found) for s in stored]
    found_hit = [any(_names_match(f, s) for s in stored) for f in found]
    if all(stored_hit) and all(found_hit):
        return "exact"
    if all(found_hit):
        return "subset"
    if all(stored_hit):
        return "superset"
    return "overlap" if any(stored_hit) else "disjoint"


def length_verdict(stored: int | None, found: int | None) -> str:
    if not found:
        return "missing"
    if not stored:
        return "new"
    error = abs(found - stored) / stored
    if error <= 0.03:
        return "within_3pct"
    return "within_10pct" if error <= 0.10 else "off"


def _norm_trope(name: str) -> str:
    """Casefolded `clean_trope_name`. standardize_trope itself needs the database and an
    embedding call, which a read-only trial must not make; this is its deterministic part."""
    cleaned = clean_trope_name(name)
    return (cleaned[0] if cleaned else name).strip().casefold()


def trope_overlap(stored: list[str], found: list[str]) -> dict[str, int]:
    stored_keys = {_norm_trope(n) for n in stored}
    found_keys = {_norm_trope(n) for n in found}
    return {"stored": len(stored_keys), "found": len(found_keys), "matched": len(stored_keys & found_keys)}


# --- scouting ---


def _validated(schema: type[BaseModel], text_value: str) -> BaseModel | None:
    try:
        return schema.model_validate_json(json_payload(text_value))
    except ValueError:
        return None


def _ask(llm: GeminiGroundedLLM, variant: str, schema: type[BaseModel], prompt: str) -> dict[str, Any]:
    if variant == "prompt_json":
        answer = llm.generate_with_grounding(prompt)
        queries, uris = answer.search_queries, answer.source_uris
        data = _validated(schema, answer.text)
        return {
            "data": data,
            "searched": bool(queries) if queries is not None else None,
            "queries": list(queries or ()),
            "sources": len(uris or ()),
        }
    structured = llm.generate_json(prompt, schema, grounded=True, caller=f"grounded_json_trial.{variant}")
    return {
        "data": structured.data,
        "searched": structured.searched,
        "queries": list(structured.search_queries or ()),
        "sources": len(structured.source_uris or ()),
    }


def _hardcover_answer(scout: HardcoverScout, title: str, author: str) -> dict[str, Any]:
    try:
        res = scout.search(title, author, format="Audiobook") or {}
    except Exception as error:  # noqa: BLE001 - one source's failure is a trial result
        return {"error": f"{type(error).__name__}: {error}", "narrators": [], "audio_minutes": None}
    names = res.get("narrator_names") or []
    return {
        "error": None,
        "narrators": [n for n in names if isinstance(n, str) and n.strip()],
        "audio_minutes": res.get("audio_minutes") or None,
    }


def _no_db_metering(tokens: Counter):
    def record(vendor: str, model: str, input_tokens: int, output_tokens: int, conversation_id: Any = None) -> None:
        tokens["calls"] += 1
        tokens["input_tokens"] += int(input_tokens or 0)
        tokens["output_tokens"] += int(output_tokens or 0)

    return record


def run_trial(
    items: list[dict[str, Any]], tokens: Counter, variants: list[str] | tuple[str, ...] = VARIANTS
) -> list[dict[str, Any]]:
    llm = GeminiGroundedLLM()
    hardcover = HardcoverScout()
    results: list[dict[str, Any]] = []
    for index, item in enumerate(items, 1):
        print(f"[{index}/{len(items)}] {item['kind']}: {item['title']} / {item['author']}", flush=True)
        if not item["author"]:
            continue
        hc = _hardcover_answer(hardcover, item["title"], item["author"]) if item["kind"] == "audiobook" else None
        for variant in variants:
            time.sleep(PAUSE_SECONDS)
            before = Counter(tokens)
            row: dict[str, Any] = {"variant": variant, "kind": item["kind"], "title": item["title"]}
            schema = AudiobookFacts if item["kind"] == "audiobook" else TropeList
            try:
                answer = _ask(llm, variant, schema, build_prompt(variant, item["kind"], item["title"], item["author"]))
            except Exception as error:  # noqa: BLE001 - a failed call is a trial result
                row.update(error=f"{type(error).__name__}: {error}", json_valid=False, searched=None, n_queries=0)
                results.append(row)
                continue
            data = answer["data"]
            row.update(
                searched=answer["searched"],
                n_queries=len(answer["queries"]),
                queries=answer["queries"],
                n_sources=answer["sources"],
                json_valid=data is not None,
            )
            if item["kind"] == "audiobook":
                found = list(data.narrators) if data else []
                row["narrators"] = found
                row["audio_minutes"] = data.audio_minutes if data else None
                row["narrator_verdict"] = narrator_verdict(item["stored_narrators"], found)
                row["length_verdict"] = length_verdict(item["stored_audio_minutes"], row["audio_minutes"])
                row["stored_narrators"] = item["stored_narrators"]
                row["stored_audio_minutes"] = item["stored_audio_minutes"]
                row["hardcover"] = hc
                row["narrator_verdict_vs_hardcover"] = narrator_verdict(hc["narrators"], found)
                row["length_verdict_vs_hardcover"] = length_verdict(hc["audio_minutes"], row["audio_minutes"])
            else:
                found = [t.trope_name for t in data.tropes] if data else []
                row["tropes"] = found
                row["trope_overlap"] = trope_overlap(item["stored_tropes"], found)
            row["input_tokens"] = tokens["input_tokens"] - before["input_tokens"]
            row["output_tokens"] = tokens["output_tokens"] - before["output_tokens"]
            row["model_calls"] = tokens["calls"] - before["calls"]
            results.append(row)
    return results


# --- summary ---


def summarise(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per variant: rates over all items, plus narrator agreement over the audiobook items that
    produced a scored verdict (`missing` and `new` have nothing to agree with)."""
    out: dict[str, dict[str, Any]] = {}
    for variant in dict.fromkeys(r["variant"] for r in rows):
        mine = [r for r in rows if r["variant"] == variant]
        scored = [r for r in mine if r.get("narrator_verdict") in SCORED_NARRATOR_VERDICTS]
        trope_rows = [r for r in mine if r.get("trope_overlap")]
        stored = sum(r["trope_overlap"]["stored"] for r in trope_rows)
        out[variant] = {
            "items": len(mine),
            "searched_rate": sum(1 for r in mine if r.get("searched")) / len(mine),
            "json_valid_rate": sum(1 for r in mine if r.get("json_valid")) / len(mine),
            "mean_searches": sum(r.get("n_queries", 0) for r in mine) / len(mine),
            "narrator_agreement": (
                sum(1 for r in scored if r["narrator_verdict"] in AGREEING_NARRATOR_VERDICTS) / len(scored)
                if scored
                else None
            ),
            "trope_recall": (sum(r["trope_overlap"]["matched"] for r in trope_rows) / stored if stored else None),
            "input_tokens": sum(r.get("input_tokens", 0) for r in mine),
            "output_tokens": sum(r.get("output_tokens", 0) for r in mine),
        }
    return out


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def print_summary(summary: dict[str, dict[str, Any]]) -> None:
    print("\n" + "=" * 100)
    header = (
        "variant",
        "items",
        "searched",
        "json_valid",
        "searches",
        "narr_agree",
        "trope_recall",
        "in_tok",
        "out_tok",
    )
    print("".join(f"{h:<22}" if i == 0 else f"{h:>12}" for i, h in enumerate(header)))
    for variant, s in summary.items():
        cells = (
            s["items"],
            _fmt(s["searched_rate"]),
            _fmt(s["json_valid_rate"]),
            _fmt(s["mean_searches"]),
            _fmt(s["narrator_agreement"]),
            _fmt(s["trope_recall"]),
            s["input_tokens"],
            s["output_tokens"],
        )
        print(f"{variant:<22}" + "".join(f"{c!s:>12}" for c in cells))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--editions", type=int, default=20, help="audiobook editions to sample (default 20)")
    parser.add_argument("--works", type=int, default=10, help="works with approved tropes to sample (default 10)")
    parser.add_argument("--seed", type=int, default=193, help="random-sample seed (default 193)")
    parser.add_argument("--out", type=Path, default=Path("grounded_json_trial.json"), help="JSON report path")
    parser.add_argument("--dry-run", action="store_true", help="print the selection only; no model or Hardcover calls")
    parser.add_argument(
        "--variants",
        nargs="+",
        choices=VARIANTS,
        default=list(VARIANTS),
        help="variants to run, e.g. --variants schema_search (default: all)",
    )
    return parser.parse_args(argv)


def build_report(
    args: argparse.Namespace, tokens: Counter, summary: dict[str, dict[str, Any]], rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """The JSON report. The transport is recorded because the searched rate depends on it:
    generateContent's grounding record leaves uncited searches out (GH #193)."""
    return {
        "generated_at": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        "args": {"editions": args.editions, "works": args.works, "seed": args.seed, "variants": list(args.variants)},
        "grounding_model": grounding_model_name(),
        "transport": grounded_llm.grounded_transport(),
        "model_calls": dict(tokens),
        "summary": summary,
        "items": rows,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set.", file=sys.stderr)
        return 2
    parsed = make_url(url)
    print(f"Database: {parsed.host}:{parsed.port} (read-only transaction)")
    items = select_items(url, args.editions, args.works, args.seed)
    print(f"Selected {len(items)} items:")
    for item in items:
        print(f"  [{item['kind']}] {item['title']} / {item['author'] or '(no author)'}")
    if args.dry_run or not items:
        return 0

    tokens: Counter = Counter()
    grounded_llm.record_llm_call = _no_db_metering(tokens)
    rows = run_trial(items, tokens, args.variants)
    summary = summarise(rows)
    report = build_report(args, tokens, summary, rows)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nReport: {args.out}")
    print_summary(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
