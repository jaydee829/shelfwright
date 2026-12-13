from dagster import Definitions, load_assets_from_modules

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.orchestration import assets, jobs, sensors
from agentic_librarian.scouts.metadata_scout import (
    AudiobookScout,
    DirectKnowledgeScout,
    GoogleBooksScout,
    HardcoverScout,
    LLMTropeScout,
    ScoutManager,
    StyleScout,
)
from agentic_librarian.scouts.open_library import OpenLibraryScout

all_assets = load_assets_from_modules([assets])


def create_scout_manager() -> ScoutManager:
    """Initialize and configure the ScoutManager with active scouts."""
    manager = ScoutManager()
    manager.register_scout(HardcoverScout(), priority=1)
    manager.register_scout(GoogleBooksScout(), priority=2)
    manager.register_scout(OpenLibraryScout(), priority=3)
    manager.register_scout(AudiobookScout(), priority=4)
    manager.register_scout(DirectKnowledgeScout(), priority=5)
    # StyleScout runs after the audiobook scouts so narrator_names is populated
    # before it scouts narrator styles. LLMTropeScout extracts deep tropes.
    manager.register_scout(StyleScout(), priority=6)
    manager.register_scout(LLMTropeScout(), priority=7)
    return manager


def create_fast_scout_manager() -> ScoutManager:
    """Fast tier (Lift 2 Stage 3): API scouts only (Hardcover, Google Books, Open Library
    since GH #201) — no LLM, so the add-a-book request returns in seconds and needs no
    Google API key."""
    manager = ScoutManager()
    manager.register_scout(HardcoverScout(), priority=1)
    manager.register_scout(GoogleBooksScout(), priority=2)
    manager.register_scout(OpenLibraryScout(), priority=3)
    return manager


def create_deep_scout_manager(legacy_style: bool = True) -> ScoutManager:
    """Deep tier (Lift 2 Stage 3): the slow LLM scouts (audiobook, style, tropes) run later
    via the Cloud Tasks internal endpoint. Audiobook/DirectKnowledge self-skip on non-audiobook
    formats; StyleScout (5) runs after them so narrator_names is populated; LLMTropeScout (6) last.

    legacy_style=False (GH #72, STYLE_SCOUT_MODE=tags) leaves the free-text StyleScout out:
    style then comes only from the evidence scout, which runs as its own task after the pass."""
    manager = ScoutManager()
    manager.register_scout(AudiobookScout(), priority=3)
    manager.register_scout(DirectKnowledgeScout(), priority=4)
    if legacy_style:
        manager.register_scout(StyleScout(), priority=5)
    manager.register_scout(LLMTropeScout(), priority=6)
    return manager


def create_completion_scout_manager() -> ScoutManager:
    """Format-completion pass (history-format-edit): the fast API scouts fetch the new
    format's edition metadata (ISBN, pages/audio minutes, publication date); the audiobook
    scouts (which self-skip on non-audiobook formats) add narrators. Deliberately NO
    LLMTropeScout and NO StyleScout — tropes and author/work styles belong to the Work,
    which a format change does not touch; narrator styles are scouted directly by
    two_phase.complete_edition."""
    manager = ScoutManager()
    manager.register_scout(HardcoverScout(), priority=1)
    manager.register_scout(GoogleBooksScout(), priority=2)
    manager.register_scout(OpenLibraryScout(), priority=3)
    manager.register_scout(AudiobookScout(), priority=4)
    manager.register_scout(DirectKnowledgeScout(), priority=5)
    return manager


defs = Definitions(
    assets=all_assets,
    jobs=[jobs.enhance_job],
    sensors=[sensors.new_file_sensor],
    resources={
        "db_manager": DatabaseManager(),
        "scout_manager": create_scout_manager(),
    },
)
