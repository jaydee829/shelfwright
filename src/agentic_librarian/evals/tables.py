"""Which tables the eval database copies from production, and which it never does.

Every table in the app's metadata must appear in exactly one set (enforced by test), so a
new table cannot silently leak reader data into an eval copy or be silently omitted.

Only ``READER_TABLES`` carries the privacy meaning: those rows never leave prod, except for
the two consenting eval readers. ``NOT_COPIED_TABLES`` also holds tables that are simply not
needed locally.
"""

CATALOG_TABLES: frozenset[str] = frozenset(
    {
        "works",
        "authors",
        "work_contributors",
        "editions",
        "edition_narrators",
        "narrators",
        "tropes",
        "work_tropes",
        "style_fields",
        "style_vocabulary",
        "work_style_tags",
        "author_scouted_style_tags",
        "author_style_tags",
        "narrator_style_tags",
        "edition_style_tags",
        "style_vocabulary_decisions",
        "style_vocabulary_digests",
        "trope_decisions",
        "trope_digests",
        # Matching treats a work as style-tagged only when a TAGGED record exists
        # (style_vocab/reads.py); without these rows the copied tags would be ignored.
        "style_scout_records",
        # GH #300: a book's series and its position in each. Catalog data only (names, ids
        # and positions from Hardcover, Open Library and title labels; no reader column).
        "series",
        "work_series",
        # GH #373: other titles a book is known under, added by the owner. Catalog data only (titles,
        # a reason, the report they came from; no reader column). The eval's lookup reads them as prod's.
        "work_alternative_titles",
    }
)

# Reader identity or reader-authored content: never copied, eval readers are seeded fresh.
READER_TABLES: frozenset[str] = frozenset(
    {
        "users",
        "reading_history",
        "suggestions",
        "to_read",
        "conversations",
        "messages",
        "usage",
        "user_credentials",
        "user_libraries",
        "access_requests",
        "import_jobs",
        "import_rows",
    }
)

NOT_COPIED_TABLES: frozenset[str] = frozenset(
    {
        # check_availability (the only reader) is not wired to any agent in the chat mesh
        # (agents/services.py), so no chat tool reads this cache during an eval run, and a
        # snapshot of live library lookups would be stale anyway. Reconsider if
        # check_availability is ever given to an agent.
        "availability_cache",
        # Daily-quota ledger for the web fallback. Chat can reach it: the enrich_and_persist_work
        # tool runs the fast pass, whose web fallback (WEB_FALLBACK_MODE=on) reads this cap and
        # writes a row per search in the run database. Not copied, so a run starts at zero
        # searches; the baseline pins the fallback off (evals/configs/baseline.toml).
        "web_fallback_searches",
        # Operator review queue for the dedup gate; not read by any chat tool.
        "detected_duplicates",
    }
)
