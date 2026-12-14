from agentic_librarian.orchestration.definitions import (
    create_completion_scout_manager,
    create_deep_scout_manager,
    create_fast_scout_manager,
)
from agentic_librarian.scouts.metadata_scout import (
    AudiobookScout,
    DirectKnowledgeScout,
    GoogleBooksScout,
    HardcoverScout,
    LLMTropeScout,
    StyleScout,
)
from agentic_librarian.scouts.open_library import OpenLibraryScout


def test_fast_manager_has_only_api_scouts_in_priority_order():
    mgr = create_fast_scout_manager()
    types = [type(s) for s, _ in mgr.scouts]
    assert types == [HardcoverScout, GoogleBooksScout, OpenLibraryScout]


def test_deep_manager_has_only_llm_scouts_in_priority_order(monkeypatch):
    # LLM scouts require a Google key at construction.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    mgr = create_deep_scout_manager()
    types = [type(s) for s, _ in mgr.scouts]
    assert types == [AudiobookScout, DirectKnowledgeScout, StyleScout, LLMTropeScout]


def test_completion_manager_composition(monkeypatch):
    """Format-completion pass (history-format-edit spec): fast API scouts + audiobook
    scouts ONLY — never LLMTropeScout (paid trope pass) or StyleScout (author/work
    styles); narrator styles are scouted directly by two_phase.complete_edition."""
    # AudiobookScout/DirectKnowledgeScout are LLMScouts — the base raises without a key.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    manager = create_completion_scout_manager()
    assert [type(s) for s, _priority in manager.scouts] == [
        HardcoverScout,
        GoogleBooksScout,
        OpenLibraryScout,
        AudiobookScout,
        DirectKnowledgeScout,
    ]


def test_every_catalog_manager_asks_open_library_after_hardcover_and_google_books(monkeypatch):
    """GH #201: Open Library is the third catalog source wherever the first two run (the
    fast pass, the format-completion pass and the Flow-1 ETL), never in the deep pass."""
    from agentic_librarian.orchestration.definitions import create_scout_manager

    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    for factory in (create_fast_scout_manager, create_completion_scout_manager, create_scout_manager):
        types = [type(s) for s, _ in factory().scouts]
        assert types[:3] == [HardcoverScout, GoogleBooksScout, OpenLibraryScout], factory.__name__
    assert OpenLibraryScout not in [type(s) for s, _ in create_deep_scout_manager().scouts]
