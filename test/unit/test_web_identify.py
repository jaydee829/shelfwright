"""GH #201 part 3: identifying a book on the web, and the bar for creating one from that alone.

The rules are pure (scouts/web_identify.py): fake evidence in, a decision out. Every clause of
the verification bar is tested by taking away that one clause from an otherwise passing case,
so a clause that stops being checked fails here. No model is called."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentic_librarian.scouts import web_identify as wi

TYPED_TITLE, TYPED_AUTHOR = "The Clockmakers Daughter", "Jane Indie"
TITLE, AUTHOR = "The Clockmaker's Daughter", "Jane Indie"
NOTE = (
    "The Clockmaker's Daughter is a 2019 fantasy novel by Jane Indie, published by a small press. "
    "It is listed on Goodreads and on the author's own site.\nVERIFIED: true"
)


def _sources(*domains: str) -> tuple[wi.WebSource, ...]:
    return tuple(
        wi.WebSource(f"https://vertexaisearch.cloud.google.com/grounding-api-redirect/{i}", d)
        for i, d in enumerate(domains)
    )


def _evidence(**changes) -> wi.WebEvidence:
    base = {
        "text": NOTE,
        "queries": ("The Clockmakers Daughter Jane Indie book",),
        "sources": _sources("goodreads.com", "janeindie.com"),
        "record": "present",
    }
    return wi.WebEvidence(**{**base, **changes})


def _record(**changes) -> wi.WebRecord:
    base = {
        "found": True,
        "title": TITLE,
        "author": AUTHOR,
        "year": 2019,
        "genres": ("Fantasy",),
        "description": "A clockmaker's daughter.",
    }
    return wi.WebRecord(**{**base, **changes})


def test_a_passing_case_is_identified_and_verified():
    found = wi.judge(TYPED_TITLE, TYPED_AUTHOR, _evidence(), _record())

    assert (found.identified, found.verified) == (True, True)
    assert found.domains == ("goodreads.com", "janeindie.com")
    assert found.book_domains == ("goodreads.com",)
    assert found.not_identified_because == () and found.not_verified_because == ()


@pytest.mark.parametrize(
    ("evidence", "record", "reason"),
    [
        pytest.param(_evidence(record="absent"), _record(), "the provider records no search", id="no_grounding_record"),
        pytest.param(
            _evidence(record="empty", queries=()), _record(), "the provider records no search", id="no_search_ran"
        ),
        pytest.param(_evidence(record=None), _record(), "the provider records no search", id="provider_cannot_report"),
        pytest.param(_evidence(), _record(found=False), "the research found no book", id="not_found"),
        pytest.param(_evidence(), _record(author=""), "the research found no book", id="no_author"),
        pytest.param(
            _evidence(),
            _record(title="The Clockmaker's Daughter: Study Guide"),
            "guide, excerpt or set",
            id="derivative",
        ),
        pytest.param(_evidence(), _record(title="The Hobbit"), "title is not a spelling", id="another_book"),
        pytest.param(_evidence(), _record(author="J.R.R. Tolkien"), "author is not a spelling", id="another_author"),
    ],
)
def test_not_identified(evidence, record, reason):
    found = wi.judge(TYPED_TITLE, TYPED_AUTHOR, evidence, record)

    assert (found.identified, found.verified) == (False, False)
    assert any(reason in why for why in found.not_identified_because)


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [
        pytest.param(
            _evidence(queries=("Jane Indie novels",)), "no search query contains the typed title", id="echo_guard"
        ),
        pytest.param(_evidence(sources=_sources("goodreads.com")), "1 distinct web domain", id="one_domain"),
        pytest.param(
            _evidence(sources=_sources("goodreads.com", "www.goodreads.com")),
            "1 distinct web domain",
            id="same_site_twice",
        ),
        pytest.param(
            _evidence(sources=_sources("en.goodreads.com", "goodreads.com")), "1 distinct web domain", id="subdomain"
        ),
        pytest.param(
            _evidence(sources=_sources("amazon.co.uk", "www.amazon.co.uk")), "1 distinct web domain", id="co_uk"
        ),
        pytest.param(
            _evidence(sources=_sources("reddit.com", "janeindie.com")), "no book-specific source", id="no_book_source"
        ),
        pytest.param(
            _evidence(text="A 2019 fantasy novel by Jane Indie.\nVERIFIED: true"),
            "does not name the found title",
            id="note_lacks_title",
        ),
        pytest.param(
            _evidence(text="The Clockmaker's Daughter is a 2019 fantasy novel.\nVERIFIED: true"),
            "does not name the found title and author",
            id="note_lacks_author",
        ),
        pytest.param(_evidence(text=NOTE.replace("VERIFIED: true", "VERIFIED: false")), "VERIFIED: true", id="false"),
        pytest.param(_evidence(text=NOTE.replace("\nVERIFIED: true", "")), "VERIFIED: true", id="no_verified_line"),
        pytest.param(_evidence(sources=()), "0 distinct web domain", id="no_sources"),
    ],
)
def test_identified_but_not_verified_when_one_clause_of_the_bar_fails(evidence, reason):
    found = wi.judge(TYPED_TITLE, TYPED_AUTHOR, evidence, _record())

    assert (found.identified, found.verified) == (True, False)
    assert any(reason in why for why in found.not_verified_because)


def test_the_model_echoing_the_typed_title_without_evidence_is_not_verified():
    """The #197 risk: asked about a book, the model hands the typed title back as if found and
    says VERIFIED, with one forum hit behind it."""
    echo = wi.WebRecord(found=True, title=TYPED_TITLE, author=TYPED_AUTHOR)
    evidence = _evidence(
        text=f"{TYPED_TITLE} by {TYPED_AUTHOR} is a book.\nVERIFIED: true",
        sources=_sources("reddit.com"),
    )

    found = wi.judge(TYPED_TITLE, TYPED_AUTHOR, evidence, echo)

    assert found.identified is True and found.verified is False


@pytest.mark.parametrize(
    ("typed", "found", "plausible"),
    [
        (("Projct Hail Mery", "Andy Wier"), ("Project Hail Mary", "Andy Weir"), True),
        (("Mistborn (Mistborn, #1)", "Brandon Sanderson"), ("Mistborn", "Brandon Sanderson"), True),
        (("Mistborn", "Sanderson"), ("Mistborn: The Final Empire", "Brandon Sanderson"), True),
        (("The Wumple", "J.R.R. Tolkien"), ("The Hobbit", "J.R.R. Tolkien"), False),
        (("The Hobbit", "Jane Indie"), ("The Hobbit", "J.R.R. Tolkien"), False),
        (("Dune", "Frank Herbert"), ("Children of Dune", "Frank Herbert"), False),
    ],
)
def test_a_correction_must_be_a_spelling_of_what_was_typed(typed, found, plausible):
    assert (wi.plausible_correction(*typed, *found) == []) is plausible


@pytest.mark.parametrize(
    ("uri", "title", "domain", "expected"),
    [
        ("https://vertexaisearch.cloud.google.com/grounding-api-redirect/x", "goodreads.com", None, "goodreads.com"),
        ("https://vertexaisearch.cloud.google.com/grounding-api-redirect/x", "www.Amazon.com", None, "amazon.com"),
        ("https://vertexaisearch.cloud.google.com/grounding-api-redirect/x", "A page title", None, None),
        ("https://www.worldcat.org/title/123", "A page title", None, "worldcat.org"),
        ("https://x.example/a", "goodreads.com", "isfdb.org", "isfdb.org"),
        (None, None, None, None),
    ],
)
def test_a_sources_domain(uri, title, domain, expected):
    assert wi.source_domain(uri, title, domain) == expected


@pytest.mark.parametrize(
    ("domain", "is_book"),
    [
        ("goodreads.com", True),
        ("en.goodreads.com", True),
        ("app.thestorygraph.com", True),
        ("notgoodreads.com", False),
        ("goodreads.com.evil.example", False),
        ("reddit.com", False),
        (None, False),
    ],
)
def test_book_specific_sources(domain, is_book):
    assert wi.is_book_domain(domain) is is_book


def test_the_research_question_asks_no_isbn_or_page_count_and_names_what_was_typed():
    prompt = wi.research_prompt(TYPED_TITLE, TYPED_AUTHOR)

    assert TYPED_TITLE in prompt and TYPED_AUTHOR in prompt
    assert "isbn" not in prompt.lower() and "page" not in prompt.lower()
    assert "VERIFIED: true" in prompt


def test_the_extraction_asks_for_names_year_genres_and_description_only():
    prompt = wi.extraction_prompt("a note")

    keys = [line.split('"')[1] for line in prompt.splitlines() if line.startswith('"')]
    assert keys == ["found", "title", "author", "first_published_year", "genres", "description"]
    assert "a note" in prompt


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '{"found": true, "title": " The  Book ", "author": "A. Writer", "first_published_year": 2019, '
            '"genres": ["Fantasy", "", 3], "description": "About it."}',
            wi.WebRecord(True, "The Book", "A. Writer", 2019, ("Fantasy",), "About it."),
        ),
        ('```json\n{"found": true, "title": "T", "author": "A"}\n```', wi.WebRecord(True, "T", "A")),
        ('{"found": "yes", "title": "T", "author": "A"}', wi.WebRecord(False, "T", "A")),
        ('{"found": true, "title": "T", "author": "A", "first_published_year": true}', wi.WebRecord(True, "T", "A")),
        ('{"found": true, "title": "T", "author": "A", "first_published_year": 12}', wi.WebRecord(True, "T", "A")),
        ('{"found": true, "title": "T", "author": "A", "genres": "Fantasy"}', wi.WebRecord(True, "T", "A")),
        ("not json", wi.WebRecord(False)),
        ("[1, 2]", wi.WebRecord(False)),
        ("", wi.WebRecord(False)),
    ],
)
def test_reading_the_extraction(text, expected):
    assert wi.parse_record(text) == expected


def test_genres_are_capped():
    record = wi.parse_record('{"found": true, "title": "T", "author": "A", "genres": ["a","b","c","d","e","f","g"]}')

    assert record.genres == ("a", "b", "c", "d", "e")


@pytest.mark.parametrize(
    ("note", "verified"),
    [
        ("text\nVERIFIED: true", True),
        ("text\n**VERIFIED:** true", True),
        ("text\nverified: TRUE.", True),
        ("VERIFIED: true\nmore\nVERIFIED: false", False),
        ("text\nVERIFIED: false", False),
        ("I verified: true facts", False),
        ("no line", False),
    ],
)
def test_the_notes_own_verified_line(note, verified):
    assert wi.stated_verified(note) is verified


class FakeSearcher:
    def __init__(self, evidence: wi.WebEvidence, extraction: str):
        self.evidence, self.extraction = evidence, extraction
        self.prompts: list[tuple[str, str]] = []

    def search(self, prompt: str) -> wi.WebEvidence:
        self.prompts.append(("search", prompt))
        return self.evidence

    def extract(self, prompt: str) -> str:
        self.prompts.append(("extract", prompt))
        return self.extraction


def test_identify_researches_then_extracts_from_the_note():
    searcher = FakeSearcher(
        _evidence(), '{"found": true, "title": "The Clockmaker\'s Daughter", "author": "Jane Indie"}'
    )

    found = wi.identify(TYPED_TITLE, TYPED_AUTHOR, searcher)

    assert [kind for kind, _ in searcher.prompts] == ["search", "extract"]
    assert searcher.prompts[0][1] == wi.research_prompt(TYPED_TITLE, TYPED_AUTHOR)
    assert NOTE in searcher.prompts[1][1]
    assert (found.identified, found.verified) == (True, True)


def test_an_empty_research_answer_is_not_extracted():
    searcher = FakeSearcher(_evidence(text=""), "{}")

    found = wi.identify(TYPED_TITLE, TYPED_AUTHOR, searcher)

    assert [kind for kind, _ in searcher.prompts] == ["search"]
    assert found.identified is False


# --- the Gemini provider, with a fake client ---------------------------------------------------------


def _response(text: str, queries: list[str] | None, chunks: list) -> SimpleNamespace:
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries, grounding_chunks=chunks)
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(grounding_metadata=meta)],
        usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5),
    )


def _chunk(uri: str, title: str) -> SimpleNamespace:
    return SimpleNamespace(web=SimpleNamespace(uri=uri, title=title, domain=None))


def _provider(monkeypatch, responses: list) -> tuple[wi.GeminiWebSearch, list, list]:
    calls, metered = [], []
    provider = wi.GeminiWebSearch.__new__(wi.GeminiWebSearch)
    provider.model_name = "gemini-2.5-flash"

    def generate_content(model, contents, config):
        calls.append((model, contents, config))
        return responses.pop(0)

    provider._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    from agentic_librarian.scouts import grounded_llm

    monkeypatch.setattr(
        grounded_llm, "_record_gemini_usage", lambda model, response, caller=None: metered.append(model)
    )
    return provider, calls, metered


def test_the_provider_reads_queries_and_source_domains_from_the_grounding_record(monkeypatch):
    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
    response = _response(
        NOTE,
        ["clockmakers daughter jane indie"],
        [_chunk(redirect + "a", "goodreads.com"), _chunk(redirect + "b", "janeindie.com"), SimpleNamespace(web=None)],
    )
    provider, calls, metered = _provider(monkeypatch, [response])

    evidence = provider.search("the question")

    assert evidence == wi.WebEvidence(
        text=NOTE,
        queries=("clockmakers daughter jane indie",),
        sources=(
            wi.WebSource(redirect + "a", "goodreads.com", title="goodreads.com"),
            wi.WebSource(redirect + "b", "janeindie.com", title="janeindie.com"),
        ),
        record="present",
    )
    assert calls == [("gemini-2.5-flash", "the question", {"tools": [{"google_search": {}}]})]
    assert metered == ["gemini-2.5-flash"]


def test_the_provider_reports_a_missing_grounding_record(monkeypatch):
    provider, _calls, _metered = _provider(monkeypatch, [_response("memory answer", None, [])])

    evidence = provider.search("q")

    assert (evidence.record, evidence.queries, evidence.sources) == ("absent", (), ())


def _extractor(monkeypatch, texts: list[str | None]) -> tuple[wi.GeminiWebSearch, list, list]:
    """A provider whose extraction goes through the grounded provider on the default
    (Interactions) transport; returns it, the create() kwargs and the usage rows."""
    from google.genai import interactions

    from agentic_librarian.scouts import grounded_llm

    monkeypatch.delenv("GROUNDED_TRANSPORT", raising=False)
    calls, metered = [], []

    def create(**kwargs):
        calls.append(kwargs)
        text = texts.pop(0)
        content = [] if text is None else [{"type": "text", "text": text}]
        return interactions.Interaction.model_validate(
            {
                "status": "completed",
                "model": "gemini-2.5-flash",
                "usage": {"total_input_tokens": 10, "total_output_tokens": 5},
                "steps": [{"type": "model_output", "content": content}],
            }
        )

    llm = grounded_llm.GeminiGroundedLLM.__new__(grounded_llm.GeminiGroundedLLM)
    llm.model_name = "gemini-2.5-flash"
    llm._client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    monkeypatch.setattr(
        grounded_llm, "record_llm_call", lambda vendor, model, i, o, conversation_id=None: metered.append((model, i, o))
    )
    provider = wi.GeminiWebSearch.__new__(wi.GeminiWebSearch)
    provider.model_name = "gemini-2.5-flash"
    provider._llm = llm
    return provider, calls, metered


EXTRACTED = {
    "found": True,
    "title": "The Clockmaker's Daughter",
    "author": "Jane Indie",
    "first_published_year": 2021,
    "genres": ["Fantasy"],
    "description": "A clockmaker's daughter.",
}


def test_extract_sends_schema_without_tools(monkeypatch, capsys):
    import json

    from agentic_librarian.scouts.schemas import WebBookRecord

    provider, calls, metered = _extractor(monkeypatch, [json.dumps(EXTRACTED)])

    text = provider.extract("extract this")

    assert json.loads(text) == EXTRACTED
    assert wi.parse_record(text) == wi.WebRecord(
        found=True,
        title="The Clockmaker's Daughter",
        author="Jane Indie",
        year=2021,
        genres=("Fantasy",),
        description="A clockmaker's daughter.",
    )
    (call,) = calls
    assert call["input"] == "extract this"
    assert call["model"] == "gemini-2.5-flash"
    assert "tools" not in call
    assert call["store"] is False
    assert call["response_format"]["schema"] == WebBookRecord.model_json_schema()
    assert call["response_format"]["mime_type"] == "application/json"
    assert metered == [("gemini-2.5-flash", 10, 5)]
    assert "grounded_search" not in capsys.readouterr().out  # no search offered, none logged


def test_extract_invalid_answer_returns_empty_string(monkeypatch):
    provider, calls, metered = _extractor(monkeypatch, ['{"found": "maybe"}', None])

    assert provider.extract("extract this") == ""
    assert wi.parse_record("") == wi.WebRecord(found=False)
    assert len(calls) == 2  # one retry, then nothing
    assert metered == [("gemini-2.5-flash", 10, 5)] * 2


def test_extract_provider_error_propagates(monkeypatch):
    """identify() lets the searcher's errors reach web_fallback, which records them."""
    provider, _calls, _metered = _extractor(monkeypatch, [])

    def boom(**_kwargs):
        raise RuntimeError("quota exceeded")

    provider._llm._client.interactions.create = boom
    with pytest.raises(RuntimeError, match="quota exceeded"):
        provider.extract("extract this")


# --- one retry when the provider records no search (live trial 2026-12-13) ----------------------------


class SequenceSearcher:
    """Answers each search with the next evidence in line."""

    def __init__(
        self,
        *evidence: wi.WebEvidence,
        extraction: str = '{"found": true, "title": "The Clockmaker\'s Daughter", "author": "Jane Indie"}',
    ):
        self.queue = list(evidence)
        self.extraction = extraction
        self.search_prompts: list[str] = []
        self.extract_prompts: list[str] = []

    def search(self, prompt):
        self.search_prompts.append(prompt)
        return self.queue.pop(0)

    def extract(self, prompt):
        self.extract_prompts.append(prompt)
        return self.extraction


NO_SEARCH = wi.WebEvidence(text="From memory: it is a novel.\nVERIFIED: true", queries=(), sources=(), record="absent")


@pytest.mark.parametrize(
    "miss",
    [
        pytest.param(NO_SEARCH, id="record_absent"),
        pytest.param(wi.WebEvidence(text="x", queries=(), sources=(), record="empty"), id="record_empty"),
        pytest.param(wi.WebEvidence(text="x", queries=(), sources=(), record="present"), id="no_queries"),
    ],
)
def test_a_search_the_provider_does_not_record_is_retried_once_with_an_exact_query(miss):
    searcher = SequenceSearcher(miss, _evidence())
    gate = []

    found = wi.identify(TYPED_TITLE, TYPED_AUTHOR, searcher, retry_allowed=lambda: gate.append(1) or True)

    assert (found.identified, found.verified, found.attempts) == (True, True, 2)
    assert gate == [1]
    assert searcher.search_prompts == [
        wi.research_prompt(TYPED_TITLE, TYPED_AUTHOR),
        wi.retry_prompt(TYPED_TITLE, TYPED_AUTHOR),
    ]
    assert f'"{TYPED_TITLE}" {TYPED_AUTHOR} book' in searcher.search_prompts[1]
    assert len(searcher.extract_prompts) == 1 and NOTE in searcher.extract_prompts[0]  # only the answer used


def test_two_searches_the_provider_does_not_record_are_not_found():
    searcher = SequenceSearcher(NO_SEARCH, NO_SEARCH)

    found = wi.identify(TYPED_TITLE, TYPED_AUTHOR, searcher, retry_allowed=lambda: True)

    assert (found.identified, found.attempts) == (False, 2)
    assert "the provider records no search" in found.not_identified_because


def test_no_retry_when_the_gate_refuses_it():
    searcher = SequenceSearcher(NO_SEARCH, _evidence())

    found = wi.identify(TYPED_TITLE, TYPED_AUTHOR, searcher, retry_allowed=lambda: False)

    assert (found.identified, found.attempts, len(searcher.search_prompts)) == (False, 1, 1)


def test_no_retry_without_a_gate_or_after_a_recorded_search():
    unrecorded = SequenceSearcher(NO_SEARCH, _evidence())
    recorded = SequenceSearcher(_evidence(), _evidence())
    asked = []

    assert wi.identify(TYPED_TITLE, TYPED_AUTHOR, unrecorded).attempts == 1
    assert wi.identify(TYPED_TITLE, TYPED_AUTHOR, recorded, retry_allowed=lambda: asked.append(1) or True).attempts == 1
    assert (len(unrecorded.search_prompts), len(recorded.search_prompts), asked) == (1, 1, [])


def test_the_retry_question_still_asks_no_isbn_or_page_count():
    prompt = wi.retry_prompt(TYPED_TITLE, TYPED_AUTHOR)

    assert "isbn" not in prompt.lower() and "page" not in prompt.lower()
    assert prompt.startswith(wi.research_prompt(TYPED_TITLE, TYPED_AUTHOR))


# --- a different volume is not a spelling fix (Codex review, PR #221) ---------------------------------


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        (("The Wandering Inn: Volume 1", "pirateaba"), ("The Wandering Inn: Volume 2", "pirateaba")),
        (("Dungeon Crawler Carl Book 4", "Matt Dinniman"), ("Dungeon Crawler Carl Book 3", "Matt Dinniman")),
        (("Beware of Chicken 2", "Casualfarmer"), ("Beware of Chicken", "Casualfarmer")),
        (("Saga Volume Two", "Brian K. Vaughan"), ("Saga Volume 3", "Brian K. Vaughan")),
    ],
)
def test_another_volume_is_not_a_correction(typed, found):
    reasons = wi.plausible_correction(*typed, *found)

    assert any("volume" in reason for reason in reasons)


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        (("Dungeon Crawler Carl Book Four", "Matt Dinniman"), ("Dungeon Crawler Carl Book 4", "Matt Dinniman")),
        (("Beware of Chiken 2", "Casualfarmer"), ("Beware of Chicken 2", "Casualfarmer")),
        (("Dungeon Crawler Carl", "Matt Dinniman"), ("Dungeon Crawler Carl", "Matt Dinniman")),
    ],
)
def test_the_same_volume_spelled_differently_is_a_correction(typed, found):
    assert wi.plausible_correction(*typed, *found) == []


def test_a_found_different_volume_is_not_identified_so_neither_retried_nor_created():
    record = _record(title="The Clockmakers Daughter 2")
    found = wi.judge("The Clockmakers Daughter 1", TYPED_AUTHOR, _evidence(), record)

    assert found.identified is False and found.verified is False
