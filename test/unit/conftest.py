import pytest


@pytest.fixture(autouse=True)
def _seed_chat_style_tags(monkeypatch):
    """GH #220: building the chat agents reads the approved style tags through a process-wide
    cache whose loader queries the database. Unit tests have no database, so each one starts
    with a fresh cache that answers with the seed; a test that needs another answer replaces it."""
    from agentic_librarian.agents import style_tags
    from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

    monkeypatch.setattr(style_tags, "_CACHE", style_tags.ApprovedVocabularyCache(lambda: SEED_VOCABULARY))
