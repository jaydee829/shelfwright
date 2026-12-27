import pytest


@pytest.fixture(autouse=True)
def _seed_chat_style_tags(monkeypatch):
    """GH #220: building the chat agents reads the approved style tags through a process-wide
    cache whose loader queries the database. Unit tests have no database, so each one starts
    with a fresh cache that answers with the seed; a test that needs another answer replaces it."""
    from agentic_librarian.agents import style_tags
    from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

    monkeypatch.setattr(style_tags, "_CACHE", style_tags.ApprovedVocabularyCache(lambda: SEED_VOCABULARY))


@pytest.fixture(autouse=True)
def _seed_genre_list(monkeypatch):
    """GH #334: the genre list is read through the same kind of cache; it starts as the seed too."""
    import logging

    from agentic_librarian.agents import genre_list
    from agentic_librarian.agents.loaded_cache import LoadedCache

    seed = genre_list.SEED_GENRES
    cache = LoadedCache(
        lambda: seed, seed=seed, check=lambda v: v, what="genres", size=len, log=logging.getLogger(__name__)
    )
    monkeypatch.setattr(genre_list, "_CACHE", cache)


@pytest.fixture(autouse=True)
def _withdraw_interactions_permission():
    """The Interactions API permission is process-wide, and the eval's opener grants it on every
    call, so without this a test that opens an eval turn would leave it granted for every later
    test, and a test expecting CHAT_INTERACTIONS_API=on to be ignored would pass or fail by order.
    The services module is reset only when already imported: importing it would load ADK."""
    import sys

    from agentic_librarian.chat import interactions

    def withdraw() -> None:
        interactions.forbid_interactions_api()
        services = sys.modules.get("agentic_librarian.agents.services")
        if services is not None:
            services._warned_interactions_ignored = False

    withdraw()
    yield
    withdraw()
