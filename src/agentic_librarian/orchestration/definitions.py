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
    # LLMTropeScout extracts deep tropes. Style is not scouted here (GH #72): the evidence
    # style scout runs as its own task and the ETL does not request it.
    manager.register_scout(LLMTropeScout(), priority=6)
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


def create_deep_scout_manager() -> ScoutManager:
    """Deep tier (Lift 2 Stage 3): the slow LLM scouts (audiobook, tropes) run later via the
    Cloud Tasks internal endpoint. Audiobook/DirectKnowledge self-skip on non-audiobook
    formats; LLMTropeScout (5) last. Style comes only from the evidence scout, which runs as
    its own task after the pass (GH #72)."""
    manager = ScoutManager()
    manager.register_scout(AudiobookScout(), priority=3)
    manager.register_scout(DirectKnowledgeScout(), priority=4)
    manager.register_scout(LLMTropeScout(), priority=5)
    return manager


def create_completion_scout_manager() -> ScoutManager:
    """Format-completion pass (history-format-edit): the fast API scouts fetch the new
    format's edition metadata (ISBN, pages/audio minutes, publication date); the audiobook
    scouts (which self-skip on non-audiobook formats) add narrators. Deliberately NO
    LLMTropeScout — tropes belong to the Work, which a format change does not touch. For an
    audiobook, two_phase.complete_edition requests the evidence style scout afterwards."""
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
