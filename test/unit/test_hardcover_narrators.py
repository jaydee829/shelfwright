"""GH #193: HardcoverScout supplies audiobook narrators from the audiobook EDITION's credits.

Hardcover credits narrators on the audio edition, not on the book. A trial on 25 prod
audiobook editions (2026-12-14) found book-level narrator credits for 1 of 25 and edition-level
ones for 19 of 25. The response shapes below follow what that trial recorded for "Whispers Under
Ground" and "A Half-Built Garden" (field names and roles as Hardcover sends them)."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout

TITLE = "Whispers Under Ground"
AUTHOR = "Ben Aaronovitch"
NARRATOR = "Kobna Holdbrook-Smith"


def _credit(name: str, role: str | None = "Author") -> dict:
    return {"author": {"name": name}, "contribution": role}


def _edition(
    edition_format: str | None,
    *,
    users: int,
    credits: list[dict] | None = None,
    isbn: str | None = None,
    audio_seconds: int | None = None,
    title: str = TITLE,
    language: str | None = "en",
    reading_format: str | None = "Listened",
) -> dict:
    return {
        "title": title,
        "isbn_13": isbn,
        "edition_format": edition_format,
        "pages": None,
        "audio_seconds": audio_seconds,
        "release_date": "2012-07-26",
        "users_count": users,
        "country": None,
        "language": {"code2": language} if language else None,
        "reading_format": {"format": reading_format} if reading_format else None,
        "contributions": credits if credits is not None else [_credit(AUTHOR)],
    }


def _search_response(title: str = TITLE, author: str = AUTHOR, book_id: str = "432534") -> dict:
    hit = {"document": {"id": book_id, "title": title, "author_names": [author], "users_read_count": 120}}
    return {"data": {"search": {"results": {"hits": [hit]}}}}


def _book_response(
    *,
    editions: list[dict],
    audio_editions: list[dict] | None = None,
    book_credits: list[dict] | None = None,
    title: str = TITLE,
) -> dict:
    book = {
        "title": title,
        "description": "The third Rivers of London novel.",
        "pages": 432,
        "release_date": "2012-07-26",
        "contributions": book_credits if book_credits is not None else [_credit(AUTHOR)],
        "moods": [],
        "genres": [],
        "editions": editions,
    }
    if audio_editions is not None:
        book["audio_editions"] = audio_editions
    return {"data": {"books": [book]}}


class _Recorder:
    """Replays Hardcover responses in order and records each GraphQL request."""

    def __init__(self, *responses: dict) -> None:
        self._responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, method: str, url: str, **kwargs) -> dict:
        self.requests.append(kwargs.get("json") or {})
        return self._responses.pop(0)


def _scout(monkeypatch, *responses: dict) -> tuple[md_scout.HardcoverScout, _Recorder]:
    scout = md_scout.HardcoverScout(api_key="replayed")
    recorder = _Recorder(*responses)
    monkeypatch.setattr(scout, "_make_request", recorder)
    return scout, recorder


# The selected edition (the Audible one, which has an ISBN) credits the narrator.
SELECTED_AUDIBLE = _edition(
    "Audible",
    users=3,
    isbn="9781780628493",
    audio_seconds=36720,
    credits=[_credit(AUTHOR), _credit(NARRATOR, "Narrator")],
)


def test_the_selected_audio_editions_narrators_win(monkeypatch):
    # A more-read audio edition credits someone else (another recording): the selected
    # edition's own credit is the one that describes the length and ISBN stored with it.
    other_recording = _edition("Audiobook", users=40, credits=[_credit(AUTHOR), _credit("A Full Cast", "Narrator")])
    scout, recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            editions=[_edition("Audiobook", users=8, audio_seconds=36840), SELECTED_AUDIBLE],
            audio_editions=[other_recording, SELECTED_AUDIBLE],
        ),
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == [NARRATOR]
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert record["audio_minutes"] == 612  # from the selected edition, as before
    assert record["isbn_13"] == "9781780628493"
    assert record["edition_format"] == "Audible"
    assert len(recorder.requests) == 2  # search + book: the edition credits ride in the book query


def test_falls_back_to_the_most_read_english_audio_edition_that_credits_a_narrator(monkeypatch):
    selected = _edition("Audiobook", users=84, isbn="9781250210357", audio_seconds=50400)
    scout, recorder = _scout(
        monkeypatch,
        _search_response("A Half-Built Garden", "Ruthanna Emrys"),
        _book_response(
            title="A Half-Built Garden",
            book_credits=[_credit("Ruthanna Emrys")],
            editions=[selected],
            audio_editions=[
                # Most read, but a boxed set that holds the book: another record's credit.
                _edition(
                    "Audible",
                    users=500,
                    title="A Half-Built Garden Boxed Set",
                    credits=[_credit("Box Set Reader", "Narrator")],
                ),
                # A German recording.
                _edition("Hörbuch", users=200, language="de", credits=[_credit("Ein Sprecher", "Narrator")]),
                selected,
                _edition(
                    "Audible",
                    users=12,
                    title="A Half-Built Garden",
                    credits=[_credit("Kate Handford", "Narrator"), _credit("Ruthanna Emrys")],
                ),
                _edition("Audiobook", users=0, language=None, credits=[_credit("Less Read Reader", "Narrator")]),
            ],
        ),
    )

    record = scout.search("A Half-Built Garden", "Ruthanna Emrys", format="audiobook")

    assert record["narrator_names"] == ["Kate Handford"]
    assert record["contributors"] == [{"name": "Ruthanna Emrys", "role": "Author"}]
    assert record["audio_minutes"] == 840  # still the selected edition's length
    assert record["isbn_13"] == "9781250210357"
    assert len(recorder.requests) == 2


def test_an_audio_edition_with_no_language_may_supply_the_narrator(monkeypatch):
    # Hardcover leaves `language` empty on many audio editions; the trial counted those.
    scout, _recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            editions=[_edition("Audiobook", users=8, isbn="9781780628493")],
            audio_editions=[_edition(None, users=5, language=None, credits=[_credit(NARRATOR, "Narrator")])],
        ),
    )

    assert scout.search(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


def test_no_narrator_credit_anywhere_gives_no_narrators(monkeypatch):
    scout, recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            editions=[_edition("Audiobook", users=8, isbn="9781780628493", audio_seconds=36840)],
            audio_editions=[_edition("Audible", users=3), _edition("Audiobook", users=1, credits=[])],
        ),
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == []
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert record["audio_minutes"] == 614
    assert len(recorder.requests) == 2


@pytest.mark.parametrize("role", ["Narrator", "narrator", "Narrated by", "NARRATION"])
def test_a_book_level_narrator_credit_is_a_narrator_not_a_work_credit(monkeypatch, role):
    # Seen once in the trial ("Impact Winter: Season 2"): the book itself credits the narrator.
    scout, _recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            book_credits=[_credit(AUTHOR), _credit(NARRATOR, role), _credit("Cover Person", "Cover Artist")],
            editions=[_edition("Audiobook", users=8, isbn="9781780628493")],
            audio_editions=[_edition("Audiobook", users=8)],
        ),
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == [NARRATOR]
    assert record["contributors"] == [
        {"name": AUTHOR, "role": "Author"},
        {"name": "Cover Person", "role": "Cover Artist"},
    ]


def test_an_edition_credit_wins_over_a_book_level_narrator_credit(monkeypatch):
    scout, _recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            book_credits=[_credit(AUTHOR), _credit("Book Level Reader", "Narrator")],
            editions=[SELECTED_AUDIBLE],
            audio_editions=[SELECTED_AUDIBLE],
        ),
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == [NARRATOR]
    assert [c["name"] for c in record["contributors"]] == [AUTHOR]


def test_one_edition_naming_a_narrator_twice_gives_one_name(monkeypatch):
    twice = _edition(
        "Audible",
        users=3,
        isbn="9781780628493",
        credits=[_credit(NARRATOR, "Narrator"), _credit("kobna holdbrook-smith", "narrator"), _credit(AUTHOR)],
    )
    scout, _recorder = _scout(monkeypatch, _search_response(), _book_response(editions=[twice], audio_editions=[twice]))

    assert scout.search(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


@pytest.mark.parametrize("fmt", ["Paperback", "hardcover", "ebook"])
def test_a_non_audiobook_request_asks_for_no_edition_credits_and_returns_no_narrator(monkeypatch, fmt):
    scout, recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            book_credits=[_credit(AUTHOR), _credit(NARRATOR, "Narrator")],
            editions=[
                _edition("Paperback", users=50, isbn="9780575097643", reading_format="Read", credits=[]),
                _edition("Kindle", users=20, isbn="9780575097650", reading_format="Ebook", credits=[]),
            ],
        ),
    )

    record = scout.search(TITLE, AUTHOR, format=fmt)

    assert len(recorder.requests) == 2
    book_query = recorder.requests[1]["query"]
    assert "audio_editions" not in book_query
    assert "reading_format_id" not in book_query
    # A print or ebook edition has no narrator, and a narrator is never a work credit.
    assert record["narrator_names"] == []
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]


def test_an_audiobook_request_folds_the_audio_editions_into_the_book_query(monkeypatch):
    scout, recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(editions=[SELECTED_AUDIBLE], audio_editions=[]),
    )

    scout.search(TITLE, AUTHOR, format="Audiobook")

    book_query = recorder.requests[1]["query"]
    assert "audio_editions: editions(" in book_query
    assert "reading_format_id: {_eq: 2}" in book_query
    assert recorder.requests[1]["variables"] == {"id": 432534}


# --- through ScoutManager: the record guard and the merge ---------------------------------------


class _GenreScout(md_scout.BaseScout):
    """A second source so the merged record is not empty when Hardcover's is refused."""

    def search(self, title: str, author: str, **kwargs) -> dict:
        return {"genres": ["Fantasy"]}


def test_scout_manager_merges_hardcover_narrators_as_narrators(monkeypatch):
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[SELECTED_AUDIBLE], audio_editions=[SELECTED_AUDIBLE])
    )
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)

    merged = manager.enrich(TITLE, AUTHOR, format="audiobook")

    assert merged["narrator_names"] == [NARRATOR]
    assert merged["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert merged["audio_minutes"] == 612
    assert merged["isbn_13"] == "9781780628493"
    assert merged["source_priority"] == ["HardcoverScout"]


class _ModelNarrators(md_scout.BaseScout):
    """Stands in for DirectKnowledgeScout: a model writes the names its own way."""

    def search(self, title: str, author: str, **kwargs) -> dict:
        return {"title": title, "narrator_names": ["kobna holdbrook smith", "Second Voice"]}


def test_hardcovers_narrators_beat_a_models(monkeypatch):
    # The model's answer comes from memory; Hardcover's is the edition's own credit. A union
    # would store the model's wrong names beside the right ones.
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[SELECTED_AUDIBLE], audio_editions=[SELECTED_AUDIBLE])
    )
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)
    manager.register_scout(_ModelNarrators(), priority=2)

    merged = manager.enrich(TITLE, AUTHOR, format="audiobook")

    assert merged["narrator_names"] == [NARRATOR]
    assert merged["narrator_source"] == "catalog"


def test_a_single_narrator_given_as_a_string_is_one_name():
    class OneName(md_scout.BaseScout):
        def search(self, title: str, author: str, **kwargs) -> dict:
            return {"narrator_names": NARRATOR}

    manager = md_scout.ScoutManager()
    manager.register_scout(OneName(), priority=1)

    assert manager.enrich(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


def test_a_narrator_from_another_books_record_never_reaches_the_merge(monkeypatch):
    # Hardcover's only hit is another book by the same author: the record guard refuses the
    # whole record, its narrator credit included.
    foxglove_edition = _edition(
        "Audible",
        users=30,
        title="Foxglove Summer",
        isbn="9781409155164",
        audio_seconds=40000,
        credits=[_credit(AUTHOR), _credit(NARRATOR, "Narrator")],
    )
    scout, _recorder = _scout(
        monkeypatch,
        _search_response("Foxglove Summer", AUTHOR, book_id="2938358"),
        _book_response(title="Foxglove Summer", editions=[foxglove_edition], audio_editions=[foxglove_edition]),
    )
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)
    manager.register_scout(_GenreScout(), priority=2)

    merged = manager.enrich(TITLE, AUTHOR, format="audiobook")

    assert merged["narrator_names"] == []
    assert merged["source_priority"] == ["_GenreScout"]
    assert merged["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert "audio_minutes" not in merged and "isbn_13" not in merged


# --- review fixes: roles, placeholders, the fallback filter, GraphQL errors -------------------------


@pytest.mark.parametrize("role", ["Reader", "Read by", "Performer", "performed by"])
def test_reader_and_performer_credits_on_the_edition_are_narrators(monkeypatch, role):
    # Live: Hardcover credits Jim Dale as "Reader" on the Sorcerer's Stone CD edition.
    edition = _edition("Audio CD", users=9, isbn="9780807281956", credits=[_credit(AUTHOR), _credit("Jim Dale", role)])
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[edition], audio_editions=[edition])
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == ["Jim Dale"]
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]


@pytest.mark.parametrize("role", ["Reader", "Performer", "Read by"])
def test_a_book_level_reader_or_performer_is_a_narrator_never_a_work_credit(monkeypatch, role):
    book_credits = [_credit(AUTHOR), _credit("Jim Dale", role)]
    audio, _ = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            book_credits=book_credits,
            editions=[_edition("Audiobook", users=8, isbn="9781780628493")],
            audio_editions=[],
        ),
    )
    paper, _ = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            book_credits=book_credits,
            editions=[_edition("Paperback", users=50, isbn="9780575097643", reading_format="Read", credits=[])],
        ),
    )

    audio_record = audio.search(TITLE, AUTHOR, format="audiobook")
    paper_record = paper.search(TITLE, AUTHOR, format="paperback")

    assert audio_record["narrator_names"] == ["Jim Dale"]
    assert paper_record["narrator_names"] == []
    for record in (audio_record, paper_record):
        assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]


@pytest.mark.parametrize("placeholder", ["Various", "Full Cast", "Various Narrators", "Unknown"])
def test_a_placeholder_credit_is_never_a_narrator(monkeypatch, placeholder):
    # The selected edition credits only a placeholder: the next edition's real name is used.
    selected = _edition(
        "Audible", users=30, isbn="9781780628493", credits=[_credit(AUTHOR), _credit(placeholder, "Narrator")]
    )
    other = _edition("Audiobook", users=4, credits=[_credit(placeholder, "Narrator"), _credit(NARRATOR, "Narrator")])
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[selected], audio_editions=[selected, other])
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert record["narrator_names"] == [NARRATOR]
    assert [c["name"] for c in record["contributors"]] == [AUTHOR]


@pytest.mark.parametrize(
    "title",
    [
        "Whispers Under Ground (BBC Radio 4 Full-Cast Dramatisation)",
        "Whispers Under Ground: A Dramatization",
        "Whispers Under Ground (Full Cast)",
        "Whispers Under Ground - BBC Radio",
        "Whispers Under Ground: A Radio Play",
        "Whispers Under Ground (Abridged)",
    ],
)
def test_the_fallback_skips_dramatisations_and_abridgements(monkeypatch, title):
    selected = _edition("Audiobook", users=8, isbn="9781780628493")
    dramatised = _edition("Audiobook", users=500, title=title, credits=[_credit("Radio Cast Member", "Narrator")])
    unabridged = _edition(
        "Audible", users=3, title="Whispers Under Ground (Unabridged)", credits=[_credit(NARRATOR, "Narrator")]
    )
    scout, _recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(editions=[selected], audio_editions=[dramatised, selected, unabridged]),
    )

    assert scout.search(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


@pytest.mark.parametrize("role", ["Adapter", "Adapted by", "Dramatised by"])
def test_the_fallback_skips_an_edition_that_credits_an_adapter(monkeypatch, role):
    # Live: Good Omens' BBC Radio 4 dramatisation keeps the plain title and credits
    # "Dirk Maggs: Adapter" beside its cast.
    selected = _edition("Audiobook", users=8, isbn="9781780628493")
    drama = _edition(
        "Audio CD",
        users=60,
        credits=[_credit("Dirk Maggs", role), _credit("Cast Member", "Narrator"), _credit(AUTHOR)],
    )
    reading = _edition("Audio CD", users=16, credits=[_credit(AUTHOR), _credit(NARRATOR, "Narrator")])
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[selected], audio_editions=[drama, reading])
    )

    assert scout.search(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


def test_the_fallback_skips_an_abridged_edition_format(monkeypatch):
    selected = _edition("Audiobook", users=8, isbn="9781780628493")
    abridged = _edition("Abridged Audiobook", users=60, credits=[_credit("Abridged Reader", "Narrator")])
    unabridged = _edition("Unabridged Audiobook", users=4, credits=[_credit(NARRATOR, "Narrator")])
    scout, _recorder = _scout(
        monkeypatch, _search_response(), _book_response(editions=[selected], audio_editions=[abridged, unabridged])
    )

    assert scout.search(TITLE, AUTHOR, format="audiobook")["narrator_names"] == [NARRATOR]


# --- which edition an audiobook request selects (GH #236 follow-up to ADR-090) ----------------------
#
# Shaped on Hardcover's answer for "Good Omens" (live, 2026-12-14): its most-used audio edition
# is the BBC Radio 4 dramatisation, which keeps the plain title and credits "Dirk Maggs: Adapter".
GO_TITLE = "Good Omens"
GO_AUTHOR = "Neil Gaiman"
GO_DRAMA = _edition(
    "Audio CD",
    users=60,
    isbn="9781910281918",
    title=GO_TITLE,
    credits=[
        _credit("Dirk Maggs", "Adapter"),
        _credit("Peter Serafinowicz", "Narrator"),
        _credit("Mark Heap", "Narrator"),
        _credit(GO_AUTHOR),
    ],
)
GO_FULL_CAST = _edition(
    "Audiobook",
    users=30,
    isbn="9780062896957",
    audio_seconds=44040,
    title="Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch: A Full Cast Production",
    credits=[_credit(GO_AUTHOR), _credit("Michael Sheen", "Narrator"), _credit("David Tennant", "Narrator")],
)
GO_READING = _edition(
    "Audio CD",
    users=16,
    isbn="9781481525497",
    audio_seconds=45120,
    title="Good Omens: The Nice and Accurate Prophecies of Agnes Nutter, Witch",
    credits=[_credit(GO_AUTHOR), _credit("Martin Jarvis", "Narrator")],
)
GO_RADIO = _edition(
    "Audio CD",
    users=3,
    isbn="9781787535909",
    audio_seconds=15540,
    title="Good Omens: The BBC Radio 4 Dramatisation",
    credits=[_credit(GO_AUTHOR), _credit("Dirk Maggs", "Adapter")],
)
GO_EDITIONS = [GO_DRAMA, GO_FULL_CAST, GO_READING, GO_RADIO]


def _good_omens(monkeypatch, editions: list[dict]) -> md_scout.HardcoverScout:
    scout, _recorder = _scout(
        monkeypatch,
        _search_response(title=GO_TITLE, author=GO_AUTHOR),
        _book_response(title=GO_TITLE, editions=editions, audio_editions=editions, book_credits=[_credit(GO_AUTHOR)]),
    )
    return scout


def test_an_audiobook_request_selects_a_reading_over_more_used_dramatisations(monkeypatch):
    record = _good_omens(monkeypatch, GO_EDITIONS).search(GO_TITLE, GO_AUTHOR, format="audiobook")

    # Everything stored with the edition comes from the reading, not from the productions.
    assert record["isbn_13"] == "9781481525497"
    assert record["audio_minutes"] == 752
    assert record["edition_format"] == "Audio CD"
    assert record["narrator_names"] == ["Martin Jarvis"]
    assert record["contributors"] == [{"name": GO_AUTHOR, "role": "Author"}]


@pytest.mark.parametrize("edition", [GO_DRAMA, GO_FULL_CAST, GO_RADIO], ids=["adapter", "full_cast", "bbc_radio"])
def test_an_isbn_match_keeps_even_a_dramatisation(monkeypatch, edition):
    # A reader who has that exact edition keeps it: the ISBN asked for wins outright.
    scout = _good_omens(monkeypatch, GO_EDITIONS)

    record = scout.search(GO_TITLE, GO_AUTHOR, format="audiobook", isbn=edition["isbn_13"])

    assert record["isbn_13"] == edition["isbn_13"]
    secs = edition["audio_seconds"]
    assert record["audio_minutes"] == (secs // 60 if secs else None)
    # The matched edition's own credits, even its cast, and ONLY them: they describe the
    # recording stored. With none (the BBC Radio CD credits only its adapter) there are none;
    # another recording's reader is never borrowed for the edition the reader holds.
    own = md_scout.HardcoverScout._narrator_credits(edition["contributions"])
    assert record["narrator_names"] == own
    assert record["narrators_from"] == (md_scout.SELECTED_EDITION if own else None)
    assert record["selected_by_isbn"] is True
    assert record["selected_edition_isbn"] == edition["isbn_13"]
    assert record["selected_is_production"] is True


def test_an_isbn_no_edition_has_falls_back_to_the_usual_choice(monkeypatch):
    record = _good_omens(monkeypatch, GO_EDITIONS).search(GO_TITLE, GO_AUTHOR, format="audiobook", isbn="9780000000002")

    assert record["isbn_13"] == "9781481525497"
    assert record["selected_by_isbn"] is False
    assert record["selected_is_production"] is False
    assert record["narrators_from"] == md_scout.SELECTED_EDITION


def test_the_record_says_where_its_narrators_came_from(monkeypatch):
    # The selected reading credits nobody, so the narrator comes from another audio edition.
    bare_reading = {**GO_READING, "contributions": [_credit(GO_AUTHOR)]}
    other_reading = _edition(
        "Audible", users=9, title=GO_TITLE, credits=[_credit(GO_AUTHOR), _credit("Stephen Briggs", "Narrator")]
    )
    record = _good_omens(monkeypatch, [bare_reading, other_reading]).search(GO_TITLE, GO_AUTHOR, format="audiobook")
    assert record["narrator_names"] == ["Stephen Briggs"]
    assert record["narrators_from"] == md_scout.OTHER_EDITION
    assert record["selected_edition_isbn"] == "9781481525497"

    scout, _recorder = _scout(
        monkeypatch,
        _search_response(),
        _book_response(
            editions=[_edition("Audiobook", users=8)],
            audio_editions=[],
            book_credits=[_credit(AUTHOR), _credit(NARRATOR, "Narrator")],
        ),
    )
    book_level = scout.search(TITLE, AUTHOR, format="audiobook")
    assert book_level["narrator_names"] == [NARRATOR]
    assert book_level["narrators_from"] == md_scout.BOOK_CREDIT


# --- a source that did not answer is not a source with no record ---------------------------------


def test_a_transport_failure_raises_and_is_never_retried_as_a_degraded_record(monkeypatch):
    # _make_request answers {} for a timeout, a refused connection, a 401 or a 5xx: that is not
    # a GraphQL answer, so the audio-free retry must not run and turn it into a thinner record.
    scout, recorder = _scout(monkeypatch, _search_response(), {})

    with pytest.raises(md_scout.SourceUnavailableError):
        scout.search(TITLE, AUTHOR, format="audiobook")
    assert len(recorder.requests) == 2


def test_a_failed_search_request_raises_rather_than_reading_as_no_record(monkeypatch):
    scout, recorder = _scout(monkeypatch, {})

    with pytest.raises(md_scout.SourceUnavailableError):
        scout.search(TITLE, AUTHOR, format="audiobook")
    assert len(recorder.requests) == 1


def test_scout_manager_keeps_enrichment_safe_when_hardcover_is_down(monkeypatch):
    scout, _recorder = _scout(monkeypatch, {})
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)

    assert manager.enrich(TITLE, AUTHOR, format="audiobook") == {}


def test_only_dramatisations_still_select_one(monkeypatch):
    # Nothing else exists: a production is better than no edition at all.
    record = _good_omens(monkeypatch, [GO_RADIO, GO_DRAMA]).search(GO_TITLE, GO_AUTHOR, format="audiobook")

    assert record["isbn_13"] == "9781910281918"  # the most used of them, as before
    assert record["narrator_names"] == ["Peter Serafinowicz", "Mark Heap"]


def test_a_print_request_is_not_filtered_for_productions(monkeypatch):
    abridged = _edition(
        "Paperback", users=50, isbn="9780000000019", title="Whispers Under Ground (Abridged)", reading_format="Read"
    )
    scout, _recorder = _scout(monkeypatch, _search_response(), _book_response(editions=[abridged]))

    assert scout.search(TITLE, AUTHOR, format="Paperback")["isbn_13"] == "9780000000019"


GRAPHQL_ERROR = {"errors": [{"message": "field 'audio_editions' not found in type: 'books'"}]}


def test_a_rejected_audio_query_is_retried_without_its_audio_parts(monkeypatch, caplog):
    plain_book = _book_response(editions=[_edition("Audiobook", users=8, isbn="9781780628493", audio_seconds=36840)])
    # GH #304: the editions with no language are dropped first. GH #300: then the series
    # links (still with the audio parts); when that fails too the audio parts were the cause,
    # and the query goes out without them and WITH the series links. A refused audio field
    # therefore fails three times and costs no series.
    scout, recorder = _scout(monkeypatch, _search_response(), GRAPHQL_ERROR, GRAPHQL_ERROR, GRAPHQL_ERROR, plain_book)
    caplog.set_level("WARNING", logger=md_scout.__name__)

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    # The record survives: ISBN, length, description; only the edition narrators are lost.
    assert record["isbn_13"] == "9781780628493"
    assert record["audio_minutes"] == 614
    assert record["description"] == "The third Rivers of London novel."
    assert record["narrator_names"] == []
    assert len(recorder.requests) == 5
    queries = [request["query"] for request in recorder.requests[1:]]
    assert [("unlabelled_editions" in q, "book_series" in q, "audio_editions" in q) for q in queries] == [
        (True, True, True),
        (False, True, True),
        (False, False, True),
        (False, True, False),
    ]
    assert queries[3].count("contributions") == 1  # the book's own credits only
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "field 'audio_editions' not found" in messages
    assert "replayed" not in messages  # the API key never reaches the log


def test_an_audio_query_answered_with_no_data_is_retried_once(monkeypatch):
    plain_book = _book_response(editions=[_edition("Audiobook", users=8, isbn="9781780628493")])
    scout, recorder = _scout(monkeypatch, _search_response(), {"data": None}, plain_book)

    assert scout.search(TITLE, AUTHOR, format="audiobook")["isbn_13"] == "9781780628493"
    assert len(recorder.requests) == 3
    # GH #304: the one retry leaves out only the editions with no language.
    retry = recorder.requests[2]["query"]
    assert "unlabelled_editions" not in retry and "audio_editions" in retry and "book_series" in retry


def test_a_failing_plain_query_is_logged_and_retried_once_for_each_optional_part(monkeypatch, caplog):
    """GH #300, GH #304: one more attempt without the editions that have no language, one
    more without the series links; the plain query is not sent twice."""
    refused = {"errors": [{"message": "rate limited"}]}
    scout, recorder = _scout(monkeypatch, _search_response(), refused, refused, refused)
    caplog.set_level("WARNING", logger=md_scout.__name__)

    assert scout.search(TITLE, AUTHOR, format="paperback") == {}
    assert len(recorder.requests) == 4
    queries = [request["query"] for request in recorder.requests[1:]]
    assert [("unlabelled_editions" in q, "book_series" in q) for q in queries] == [
        (True, True),
        (False, True),
        (False, False),
    ]
    assert "rate limited" in " ".join(r.getMessage() for r in caplog.records)


def test_a_book_that_does_not_exist_is_not_retried(monkeypatch):
    scout, recorder = _scout(monkeypatch, _search_response(), {"data": {"books": []}})

    assert scout.search(TITLE, AUTHOR, format="audiobook") == {}
    assert len(recorder.requests) == 2
