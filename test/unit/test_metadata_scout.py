from unittest.mock import MagicMock, patch

import pytest

import agentic_librarian.scouts.metadata_scout as md_scout


@pytest.fixture(autouse=True)
def mock_gemini_api_key(request):
    """Mock the Gemini key ONLY for non-live tests."""
    if "api_dependent" in request.keywords:
        yield
    else:
        with patch.dict("os.environ", {"GEMINI_API_KEY": "mock_key"}):
            yield


@pytest.mark.parametrize(
    "mock_json,expected_title,expected_authors",
    [
        (
            {
                "items": [
                    {
                        "id": "test_id",
                        "volumeInfo": {
                            "title": "Test Book",
                            "authors": ["Test Author"],
                            "publishedDate": "2020-01-01",
                            "categories": ["Fiction"],
                        },
                    }
                ]
            },
            "Test Book",
            ["Test Author"],
        ),
    ],
)
def test_google_books_scout_search(monkeypatch, mock_json, expected_title, expected_authors):
    scout = md_scout.GoogleBooksScout(api_key="key")
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: mock_json)

    metadata = scout.search("Title", "Author")
    assert metadata["title"] == expected_title

    # Extract names from contributors list
    author_names = [c["name"] for c in metadata["contributors"] if c["role"] == "Author"]
    assert author_names == expected_authors


def test_api_scout_session_retries_transient_http_errors():
    # The Google Books enrichment burst 429s (REC-016/020); APIScout must retry transient 429/5xx
    # with backoff instead of dropping a book's metadata.
    from urllib3.util.retry import Retry

    scout = md_scout.GoogleBooksScout(api_key="key")
    retry = scout._session.get_adapter("https://www.googleapis.com").max_retries
    assert isinstance(retry, Retry)
    for code in (429, 500, 502, 503, 504):
        assert code in retry.status_forcelist
    assert retry.total >= 3


def test_hardcover_scout_shares_the_retrying_session():
    # Hardcover is an APIScout too, so it inherits the same transient-error retry.
    scout = md_scout.HardcoverScout(api_key="key")
    retry = scout._session.get_adapter("https://api.hardcover.app").max_retries
    assert 429 in retry.status_forcelist


def test_scout_manager_merging():
    """Verify that ScoutManager correctly merges and prioritizes data from multiple scouts."""
    manager = md_scout.ScoutManager()

    class FakeScout(md_scout.BaseScout):
        def __init__(self, data):
            super().__init__()
            self.data = data

        def search(self, t, a, **k):
            return self.data

    scout1 = FakeScout({"title": "Priority 1", "page_count": 100})
    scout2 = FakeScout({"title": "Priority 2", "description": "Desc 2"})

    manager.register_scout(scout1, priority=1)
    manager.register_scout(scout2, priority=2)

    result = manager.enrich("Original", "Author")

    # 1. Priority 1 wins for title
    assert result["title"] == "Priority 1"
    # 2. Both fields captured
    assert result["page_count"] == 100
    assert result["description"] == "Desc 2"
    # 3. Source tracking
    assert "FakeScout" in result["source_priority"]


def test_scout_manager_merges_tropes_and_narrators_and_drops_legacy_style_keys():
    """enrich() surfaces LLMTropeScout tropes and audiobook narrators into the merged record.
    Free-text style keys a scout might still return are not merged (GH #72): nothing
    downstream stores them any more."""
    manager = md_scout.ScoutManager()

    class FakeScout(md_scout.BaseScout):
        def __init__(self, data):
            super().__init__()
            self.data = data

        def search(self, t, a, **k):
            return self.data

    legacy_style_scout = FakeScout(
        {
            "author_style": {"pacing": "fast"},
            "work_style": {"perspective": "1st person"},
            "narrator_styles": {"Ray Porter": {"pacing": "brisk"}},
            "narrator_names": ["Ray Porter"],
        }
    )
    trope_scout = FakeScout({"tropes": [{"trope_name": "The Chosen One", "relevance_score": 0.9}]})
    manager.register_scout(legacy_style_scout, priority=1)
    manager.register_scout(trope_scout, priority=2)

    result = manager.enrich("Title", "Author")

    assert result["enriched_tropes"] == [{"trope_name": "The Chosen One", "relevance_score": 0.9}]
    assert result["narrator_names"] == ["Ray Porter"]
    assert {"author_style", "work_style", "narrator_styles"}.isdisjoint(result)


def test_create_scout_manager_registers_the_trope_scout_and_no_style_scout():
    """ENV-015: LLMTropeScout must be wired into the live ScoutManager. The legacy
    StyleScout is retired (GH #72)."""
    from agentic_librarian.orchestration.definitions import create_scout_manager

    manager = create_scout_manager()
    registered = {type(scout).__name__ for scout, _ in manager.scouts}

    assert "StyleScout" not in registered
    assert "LLMTropeScout" in registered
    # The previously-registered scouts must remain.
    assert {"HardcoverScout", "GoogleBooksScout", "DirectKnowledgeScout"} <= registered
    # GH #193: the Custom Search JSON API shuts down on 2027-01-01.
    assert "AudiobookScout" not in registered


def test_safe_extract_json_handles_fences_prose_and_none():
    """Grounded LLM output may be fenced, prose-wrapped, or empty."""
    scout = md_scout.LLMTropeScout(api_key="fake-key")

    assert scout._safe_extract_json('```json\n{"a": 1}\n```', "t", "a") == {"a": 1}
    assert scout._safe_extract_json('Here you go:\n{"a": 1}\nThanks.', "t", "a") == {"a": 1}
    assert scout._safe_extract_json(None, "t", "a") is None


def test_extract_text_falls_back_to_candidate_parts():
    """When response.text is empty (grounded responses), text comes from the candidate parts."""

    from agentic_librarian.scouts.grounded_llm import _extract_text

    direct = MagicMock()
    direct.text = "hello"
    assert _extract_text(direct) == "hello"

    grounded = MagicMock()
    grounded.text = None
    part = MagicMock()
    part.text = '{"x": 1}'
    grounded.candidates = [MagicMock(content=MagicMock(parts=[part]))]
    assert _extract_text(grounded) == '{"x": 1}'


@pytest.mark.api_dependent
def test_enrich_with_real_scouts_produces_tropes():
    """Live: the wired scouts actually produce tropes via Gemini (grounding on)."""
    from agentic_librarian.orchestration.definitions import create_scout_manager

    manager = create_scout_manager()
    result = manager.enrich("The Way of Kings", "Brandon Sanderson", format="hardcover")

    assert result["enriched_tropes"], "expected non-empty enriched_tropes from LLMTropeScout"


def test_hardcover_select_hit_prefers_author_match_and_reads():
    import agentic_librarian.scouts.metadata_scout as md_scout

    scout = md_scout.HardcoverScout(api_key="key")
    hits = [
        {
            "document": {
                "id": "999",
                "title": "Workbook on The Spanish Love Deception",
                "author_names": ["Elena Armas"],
                "users_read_count": 50,
            }
        },
        {
            "document": {
                "id": "1",
                "title": "The Spanish Love Deception",
                "author_names": ["Elena Armas"],
                "users_read_count": 578,
            }
        },
        {"document": {"id": "2", "title": "The Spanish Love Deception", "author_names": [], "users_read_count": 1}},
    ]
    assert scout._select_hit(hits, "Elena Armas") == 1  # canonical (companion excluded, max reads, author match)
    assert scout._select_hit([], "Elena Armas") is None


def test_hardcover_select_hit_ignores_blank_author_names():
    import agentic_librarian.scouts.metadata_scout as md_scout

    # A blank author_name ("") must not falsely author-match (else any query matches it). The real
    # author's hit wins even with far fewer reads.
    scout = md_scout.HardcoverScout(api_key="key")
    hits = [
        {"document": {"id": "9", "title": "X", "author_names": [""], "users_read_count": 999}},
        {"document": {"id": "1", "title": "X", "author_names": ["Elena Armas"], "users_read_count": 5}},
    ]
    assert scout._select_hit(hits, "Elena Armas") == 1


def test_hardcover_search_two_step_parses_canonical_book(monkeypatch):
    import agentic_librarian.scouts.metadata_scout as md_scout

    scout = md_scout.HardcoverScout(api_key="key")
    search_resp = {
        "data": {
            "search": {
                "results": {
                    "hits": [
                        {
                            "document": {
                                "id": "999",
                                "title": "Workbook on The Spanish Love Deception",
                                "author_names": ["Elena Armas"],
                                "users_read_count": 50,
                            }
                        },
                        {
                            "document": {
                                "id": "1",
                                "title": "The Spanish Love Deception",
                                "author_names": ["Elena Armas"],
                                "users_read_count": 578,
                            }
                        },
                    ]
                }
            }
        }
    }
    books_resp = {
        "data": {
            "books": [
                {
                    "title": "The Spanish Love Deception",
                    "description": "A rom-com.",
                    "pages": 488,
                    "release_date": "2021-02-23",
                    "contributions": [{"author": {"name": "Elena Armas"}, "contribution": "Author"}],
                    "moods": [{"tagSlug": "funny"}],
                    "genres": [{"tagSlug": "romance"}],
                    "editions": [
                        {
                            "title": "The Spanish Love Deception",
                            "language": {"code2": "en"},
                            "isbn_13": "9781250000001",
                            "edition_format": "Hardcover",
                            "pages": 500,
                            "audio_seconds": None,
                            "release_date": "2022-01-01",
                            "country": {"name": "United Kingdom"},
                        },
                        {
                            "title": "The Spanish Love Deception",
                            "language": {"code2": "en"},
                            "isbn_13": "9781250000002",
                            "edition_format": "Paperback",
                            "pages": 488,
                            "audio_seconds": None,
                            "release_date": "2021-02-23",
                            "country": {"name": "United States of America"},
                        },
                    ],
                }
            ]
        }
    }
    responses = iter([search_resp, books_resp])
    captured = {}

    def fake_make_request(method, url, **kwargs):
        captured.setdefault("ids", []).append(kwargs.get("json", {}).get("variables"))
        return next(responses)

    monkeypatch.setattr(scout, "_make_request", fake_make_request)
    md = scout.search("The Spanish Love Deception", "Elena Armas", format="Paperback")

    assert md["title"] == "The Spanish Love Deception"
    assert md["description"] == "A rom-com."
    assert md["page_count"] == 488  # the US Paperback edition, not the UK Hardcover
    assert md["isbn_13"] == "9781250000002"
    assert [c["name"] for c in md["contributors"]] == ["Elena Armas"]
    assert md["genres"] == {"romance"} and md["moods"] == {"funny"}
    assert captured["ids"][1] == {"id": 1}  # second call queried the canonical book id (1), not the workbook (999)


def test_hardcover_search_returns_empty_when_no_hits(monkeypatch):
    import agentic_librarian.scouts.metadata_scout as md_scout

    scout = md_scout.HardcoverScout(api_key="key")
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: {"data": {"search": {"results": {"hits": []}}}})
    assert scout.search("Nonexistent", "Nobody") == {}


@pytest.mark.api_dependent
def test_hardcover_live_returns_metadata_for_known_title():
    import agentic_librarian.scouts.metadata_scout as md_scout

    md = md_scout.HardcoverScout().search("The Spanish Love Deception", "Elena Armas", format="ebook")
    assert md, "Hardcover returned nothing for a known title"
    assert md.get("description")
    assert md.get("page_count")


def test_google_books_warns_once_without_key(capsys, monkeypatch):
    import agentic_librarian.scouts.metadata_scout as md_scout

    monkeypatch.delenv("GOOGLE_BOOKS_API_KEY", raising=False)
    monkeypatch.setattr(md_scout, "_gbooks_nokey_warned", False)  # auto-restored on teardown
    scout = md_scout.GoogleBooksScout()
    monkeypatch.setattr(scout, "_make_request", lambda *a, **k: {})
    scout.search("T", "A")
    scout.search("T2", "A2")
    out = capsys.readouterr().out
    assert out.count("no GOOGLE_BOOKS_API_KEY") == 1


def test_enrich_isolates_a_failing_scout(capsys):
    import agentic_librarian.scouts.metadata_scout as md_scout

    class GoodScout(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            return {"genres": ["g1"]}

    class BoomScout(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            raise RuntimeError("429 boom")

    mgr = md_scout.ScoutManager()
    mgr.register_scout(GoodScout(), priority=1)
    mgr.register_scout(BoomScout(), priority=2)

    merged = mgr.enrich("T", "A")  # must NOT raise
    assert "g1" in merged["genres"]
    assert "BoomScout scout failed" in capsys.readouterr().out


@pytest.mark.api_dependent
def test_claude_grounded_scouts_produce_tropes(monkeypatch):
    """Live (needs an authenticated claude CLI): AGENT_BACKEND=claude yields usable trope JSON."""
    monkeypatch.setenv("AGENT_BACKEND", "claude")
    from agentic_librarian.scouts.metadata_scout import LLMTropeScout

    tropes = LLMTropeScout(api_key="x").search("The Way of Kings", "Brandon Sanderson")
    assert tropes.get("tropes"), "expected non-empty tropes from the Claude LLMTropeScout"


def test_enrich_returns_empty_when_no_scout_contributes():
    """#98: a title no scout can confirm must be falsy — revives the 404/not_found paths."""

    class FailingScout(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            raise RuntimeError("boom")

    class EmptyScout(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            return {}

    manager = md_scout.ScoutManager()
    manager.register_scout(FailingScout(), priority=1)
    manager.register_scout(EmptyScout(), priority=2)

    assert manager.enrich(title="asdfjkl", author="Nobody") == {}


def test_enrich_truthy_when_a_scout_contributes():
    class GenreScout(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            return {"genres": {"Fantasy"}}

    manager = md_scout.ScoutManager()
    manager.register_scout(GenreScout(), priority=1)

    result = manager.enrich(title="Real Book", author="Real Author")
    assert result and result["source_priority"] == ["GenreScout"]


# --- DirectKnowledgeScout on an enforced schema with search (GH #193) ---------------------------------


class _JsonLLM:
    """A GroundedLLM whose generate_json answers come from a queue; records every call."""

    def __init__(self, *answers, prose: str = "", prose_queries=None, prose_record=None, prose_complete=True):
        self.answers = list(answers)
        # True models the Interactions record (lists every search); False the generateContent one.
        self._prose_complete = prose_complete
        self.json_calls: list[dict] = []
        self.prose_calls: list[str] = []
        self.generate_calls: list[str] = []
        self._prose = prose
        self._prose_queries = prose_queries
        self._prose_record = prose_record

    def generate(self, prompt, grounded=True):
        self.generate_calls.append(prompt)
        return self._prose

    def generate_with_grounding(self, prompt):
        from agentic_librarian.scouts.grounded_llm import GroundedAnswer

        self.prose_calls.append(prompt)
        return GroundedAnswer(
            self._prose, self._prose_queries, (), self._prose_record, record_complete=self._prose_complete
        )

    def generate_json(self, prompt, schema, grounded=True, caller="grounded_llm.generate_json"):
        self.json_calls.append({"prompt": prompt, "schema": schema, "grounded": grounded, "caller": caller})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _facts(data, searched=True, queries=("project hail mary audiobook",)):
    from agentic_librarian.scouts.grounded_llm import RECORD_EMPTY, RECORD_PRESENT, StructuredAnswer

    if searched is None:
        return StructuredAnswer(data, None, None, None, None, "{}")
    return StructuredAnswer(
        data, searched, queries if searched else (), (), RECORD_PRESENT if searched else RECORD_EMPTY, "{}"
    )


def _hail_mary():
    from agentic_librarian.scouts.schemas import AudiobookFacts

    return AudiobookFacts(title="Project Hail Mary", narrators=["Ray Porter"], audio_minutes=970)


def _audiobook_scout(llm):
    return md_scout.DirectKnowledgeScout(api_key="fake-key", llm=llm)


def test_audiobook_uses_schema_with_search():
    from agentic_librarian.scouts.schemas import AudiobookFacts

    llm = _JsonLLM(_facts(_hail_mary()))
    _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir")

    assert len(llm.json_calls) == 1
    call = llm.json_calls[0]
    assert call["schema"] is AudiobookFacts
    assert call["grounded"] is True
    assert call["caller"] == "metadata_scout.direct_knowledge"
    assert "Project Hail Mary" in call["prompt"] and "Andy Weir" in call["prompt"]
    # schema_search: the schema carries the shape, so the prompt no longer asks for JSON text.
    assert "json" not in call["prompt"].lower()
    assert llm.generate_calls == [] and llm.prose_calls == []


def test_audiobook_maps_fields():
    llm = _JsonLLM(_facts(_hail_mary()))
    result = _audiobook_scout(llm).search("Project Hail Mary", "Andy Weir", format="audiobook")

    assert result == {"title": "Project Hail Mary", "narrator_names": ["Ray Porter"], "audio_minutes": 970}


def test_audiobook_answer_without_search_is_not_used():
    llm = _JsonLLM(_facts(_hail_mary(), searched=False))
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}


def test_audiobook_unknown_search_is_used():
    """The Claude provider cannot report its searches (None): its answer is used, as today."""
    llm = _JsonLLM(_facts(_hail_mary(), searched=None))
    result = _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir")

    assert result == {"title": "Project Hail Mary", "narrator_names": ["Ray Porter"], "audio_minutes": 970}


def test_audiobook_no_valid_answer_is_empty():
    llm = _JsonLLM(_facts(None))
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}


def test_audiobook_answer_with_no_facts_is_empty():
    """'Leave the fields empty' must not count as a contributing source (GH #98)."""
    from agentic_librarian.scouts.schemas import AudiobookFacts

    llm = _JsonLLM(_facts(AudiobookFacts(title="Project Hail Mary", narrators=[], audio_minutes=None)))
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}


def test_audiobook_provider_error_still_reaches_scout_manager():
    """An outage (bad key, quota) is not "no data": it propagates, and ScoutManager prints a
    "scout failed" warning, as it did before the schema."""
    llm = _JsonLLM(RuntimeError("API key not valid"))
    with pytest.raises(RuntimeError, match="API key not valid"):
        _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir")


def test_audiobook_schema_unsupported_falls_back_to_prompt_json():
    from agentic_librarian.scouts.grounded_llm import RECORD_PRESENT, SchemaUnsupportedError

    llm = _JsonLLM(
        SchemaUnsupportedError("gemini-x rejected the response schema"),
        prose='{"title": "Project Hail Mary", "narrators": ["Ray Porter"], "audio_minutes": 970}',
        prose_queries=("project hail mary audiobook",),
        prose_record=RECORD_PRESENT,
    )
    result = _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir")

    assert result == {"title": "Project Hail Mary", "narrator_names": ["Ray Porter"], "audio_minutes": 970}
    assert len(llm.json_calls) == 1
    # Exactly one prompt-JSON call, through the path that reports the search record.
    assert len(llm.prose_calls) == 1 and llm.generate_calls == []
    assert "json" in llm.prose_calls[0].lower()


def test_audiobook_schema_unsupported_fallback_without_search_is_not_used():
    from agentic_librarian.scouts.grounded_llm import RECORD_EMPTY, SchemaUnsupportedError

    llm = _JsonLLM(
        SchemaUnsupportedError("gemini-x rejected the response schema"),
        prose='{"title": "Project Hail Mary", "narrators": ["Ray Porter"], "audio_minutes": 970}',
        prose_queries=(),
        prose_record=RECORD_EMPTY,
    )
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}
    assert len(llm.prose_calls) == 1


def test_audiobook_schema_unsupported_fallback_unparseable_is_empty():
    from agentic_librarian.scouts.grounded_llm import RECORD_PRESENT, SchemaUnsupportedError

    llm = _JsonLLM(
        SchemaUnsupportedError("gemini-x rejected the response schema"),
        prose="I could not find it.",
        prose_queries=("q",),
        prose_record=RECORD_PRESENT,
    )
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}
    assert len(llm.prose_calls) == 1


def test_audiobook_schema_unsupported_fallback_invalid_shape_is_empty():
    """The fallback validates with AudiobookFacts: a list where a number belongs loses the answer."""
    from agentic_librarian.scouts.grounded_llm import RECORD_PRESENT, SchemaUnsupportedError

    llm = _JsonLLM(
        SchemaUnsupportedError("gemini-x rejected the response schema"),
        prose='{"title": "Project Hail Mary", "narrators": ["Ray Porter"], "audio_minutes": ["970"]}',
        prose_queries=("q",),
        prose_record=RECORD_PRESENT,
    )
    assert _audiobook_scout(llm).scout_audiobook("Project Hail Mary", "Andy Weir") == {}
    assert len(llm.prose_calls) == 1


# --- what the audiobook scout hands on is cleaned (reviewer's probe cases) -----------------------------


def _probe(data: dict) -> dict:
    from agentic_librarian.scouts.schemas import AudiobookFacts

    facts = AudiobookFacts.model_validate({"narrators": [], "audio_minutes": None, **data})
    return _audiobook_scout(_JsonLLM(_facts(facts))).scout_audiobook("A Title", "An Author")


def test_audiobook_html_entities_are_unescaped():
    """The trial returned "Esm&eacute; Creed-Miles", which would create a second narrator row."""
    assert _probe({"title": "Tom &amp; Jerry", "narrators": ["Esm&eacute; Creed-Miles"], "audio_minutes": 600}) == {
        "title": "Tom & Jerry",
        "narrator_names": ["Esmé Creed-Miles"],
        "audio_minutes": 600,
    }


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"narrators": [""]}, id="empty-name"),
        pytest.param({"narrators": ["Full Cast"]}, id="placeholder"),
        pytest.param({"narrators": ["  ", "Various Narrators"], "audio_minutes": 0}, id="placeholders-zero"),
        pytest.param({"narrators": [], "audio_minutes": -5}, id="negative"),
        pytest.param({"narrators": [], "audio_minutes": 10**9}, id="absurd"),
    ],
)
def test_audiobook_nothing_usable_after_cleaning_is_empty(data):
    assert _probe(data) == {}


def test_audiobook_placeholders_are_dropped_but_real_names_kept():
    assert _probe({"narrators": ["Full Cast", "Ray Porter", "ray porter", ""], "audio_minutes": 970}) == {
        "title": None,
        "narrator_names": ["Ray Porter"],
        "audio_minutes": 970,
    }


@pytest.mark.parametrize(("minutes", "kept"), [(0, None), (-5, None), (10**9, None), (1, 1), (6000, 6000)])
def test_audiobook_implausible_length_is_missing(minutes, kept):
    result = _probe({"narrators": ["Ray Porter"], "audio_minutes": minutes})
    assert result["audio_minutes"] == kept
    assert result["narrator_names"] == ["Ray Porter"]
