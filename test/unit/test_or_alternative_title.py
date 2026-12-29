"""A title asked for, then an alternative title that begins with "or": one work (eval 2026-12-29).

The chat's search asked for "Cast Away" by Francesca de Tores. Hardcover's pick, the author's
"Cast Away: or, the Surprising Adventures of Alexander Selkirk", was refused because the results
also held a "Cast Away" that lists nobody: the rule of #145 reads such a hit as the plain title
existing in the source, so a weaker subtitle match must not stand in for it. That rule stays.
Only a record whose subtitle BEGINS WITH "or" is taken as the same work whatever the other hits
are, and every other check of the subtitle tier still runs on it.

The shapes are an independent review's of PR #387 (scripted responses through the real scouts):
a wider mend accepted every "refused" row below, storing another book's ISBN and genres."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md
from agentic_librarian.scouts import open_library as ol
from agentic_librarian.scouts import record_guard as rg

A = "Ann Author"


def _hardcover(hits: list) -> md.HardcoverScout:
    by_id = {int(h["document"]["id"]): h["document"] for h in hits}
    scout = md.HardcoverScout(api_key="replayed")

    def answer(method, url, **kwargs):
        body = kwargs["json"]
        if "search(" in body["query"]:
            return {"data": {"search": {"results": {"hits": hits, "found": len(hits)}}}}
        doc = by_id[body["variables"]["id"]]
        contributions = [{"author": {"name": n}, "contribution": "Author"} for n in doc["author_names"]]
        return {"data": {"books": [{"title": doc["title"], "contributions": contributions, "editions": []}]}}

    scout._make_request = answer
    return scout


def _hit(book_id, title, authors, readers=50, series=None, pos=None, compilation=False) -> dict:
    doc = {
        "id": str(book_id),
        "title": title,
        "author_names": list(authors),
        "users_read_count": readers,
        "isbns": ["x"],
        "series_names": series or [],
        "alternative_titles": [],
        "compilation": compilation,
    }
    if pos is not None:
        doc["featured_series_position"] = pos
    return {"document": doc}


def _google(items: list) -> md.GoogleBooksScout:
    scout = md.GoogleBooksScout(api_key="replayed")
    scout._make_request = lambda method, url, **kwargs: {"items": items}
    return scout


def _vol(volume_id, title, authors, subtitle=None) -> dict:
    info = {"title": title, "language": "en"}
    if subtitle:
        info["subtitle"] = subtitle
    if authors is not None:
        info["authors"] = list(authors)
    return {"id": volume_id, "volumeInfo": info, "saleInfo": {"isEbook": True}}


def _openlib(docs: list) -> ol.OpenLibraryScout:
    scout = ol.OpenLibraryScout()

    def fetch(method, url, **kwargs):
        return {"docs": docs} if url.endswith("search.json") else {"entries": []}

    scout._fetch_json = fetch
    return scout


def _ol_doc(key, title, authors, subtitle=None) -> dict:
    doc = {"key": f"/works/{key}", "title": title}
    if subtitle:
        doc["subtitle"] = subtitle
    if authors is not None:
        doc["author_name"] = list(authors)
    return doc


def _verdict(scout, asked: str) -> str | None:
    """The guard's refusal of what the scout picked (None: accepted); "no record" when it picked nothing."""
    record = scout.search(asked, A, format="ebook")
    if not record:
        return "no record"
    return rg.judge_record(record, title=asked, author=A)


# Each a record the wider mend accepted: a later volume, a companion, another edition or a set, beside
# a same-titled hit that lists nobody. Refused here, as before PR #387.
REFUSED = [
    pytest.param(
        lambda: _hardcover(
            [
                _hit(1, "Mistborn", []),
                _hit(2, "Mistborn: The Well of Ascension", [A], series=["The Mistborn Saga"], pos=2),
            ]
        ),
        "Mistborn",
        id="hc_sequel_series_named_otherwise",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Mistborn", []), _hit(2, "Mistborn: The Well of Ascension", [A])]),
        "Mistborn",
        id="hc_sequel_no_series",
    ),
    pytest.param(
        lambda: _hardcover(
            [
                _hit(1, "Red Rising", []),
                _hit(2, "Red Rising: Sons of Ares", [A, "Rik Hoskin"], series=["Red Rising: Sons of Ares"]),
            ]
        ),
        "Red Rising",
        id="hc_companion",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Hidden Figures", []), _hit(2, "Hidden Figures: Young Readers' Edition", [A])]),
        "Hidden Figures",
        id="hc_young_readers_edition",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Saga", []), _hit(2, "Saga: Volume Two", [A])]),
        "Saga",
        id="hc_number_word",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Dune", []), _hit(2, "Dune: Part Two", [A])]),
        "Dune",
        id="hc_part_two",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Wool", []), _hit(2, "Wool: The Complete Trilogy", [A])]),
        "Wool",
        id="hc_set_without_the_flag",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "Wool", []), _hit(2, "Wool: Abridged", [A])]),
        "Wool",
        id="hc_abridged",
    ),
    pytest.param(
        lambda: _hardcover([_hit(1, "The Lottery", []), _hit(2, "The Lottery: And Other Stories", [A])]),
        "The Lottery",
        id="hc_collection",
    ),
    pytest.param(
        lambda: _google([_vol("g1", "Mistborn", None), _vol("g2", "Mistborn", [A], subtitle="The Well of Ascension")]),
        "Mistborn",
        id="gb_sequel",
    ),
    pytest.param(
        lambda: _google(
            [
                _vol("g1", "Dungeon Crawler Carl: Dungeon Crawler Carl, Book One", None),
                _vol("g2", "Dungeon Crawler Carl", [A], subtitle="Carl's Doomsday Scenario"),
            ]
        ),
        "Dungeon Crawler Carl",
        id="gb_live_dcc_shape",
    ),
    pytest.param(
        lambda: _google([_vol("g1", "Wool", None), _vol("g2", "Wool", [A], subtitle="The Complete Silo Trilogy")]),
        "Wool",
        id="gb_set_without_a_derivative_word",
    ),
    pytest.param(
        lambda: _google(
            [_vol("g1", "Hidden Figures", None), _vol("g2", "Hidden Figures", [A], subtitle="Young Readers' Edition")]
        ),
        "Hidden Figures",
        id="gb_young_readers_edition",
    ),
    pytest.param(
        lambda: _openlib(
            [_ol_doc("W1", "Mistborn", None), _ol_doc("W2", "Mistborn", [A], subtitle="The Well of Ascension")]
        ),
        "Mistborn",
        id="ol_sequel",
    ),
]


@pytest.mark.parametrize(("scout", "asked"), REFUSED)
def test_a_subtitled_record_beside_a_same_titled_one_that_lists_nobody_is_still_refused(scout, asked):
    verdict = _verdict(scout(), asked)

    assert verdict is not None
    assert verdict == "no record" or verdict.startswith("subtitle match: the source had a direct title match")


OR_TITLES = [
    pytest.param("Cast Away", "Cast Away: or, the Surprising Adventures of Alexander Selkirk", id="colon_or_comma"),
    pytest.param("Twelfth Night", "Twelfth Night, or What You Will", id="comma_or"),
    pytest.param("Frankenstein", "Frankenstein; or, The Modern Prometheus", id="semicolon_or_comma"),
    pytest.param("Frankenstein", "Frankenstein: Or the Modern Prometheus", id="colon_capital_or"),
]


@pytest.mark.parametrize(("asked", "full"), OR_TITLES)
def test_an_or_alternative_title_is_taken_on_every_source(asked, full):
    lead, _sep, rest = full.partition(":") if ":" in full else (full, "", "")
    scouts = {
        "hardcover": _hardcover([_hit(1, asked, [], readers=400), _hit(2, full, [A])]),
        "google_title": _google([_vol("g1", asked, None), _vol("g2", full, [A])]),
        "open_library_title": _openlib([_ol_doc("W1", asked, None), _ol_doc("W2", full, [A])]),
    }
    if rest:
        scouts["google_subtitle"] = _google([_vol("g1", asked, None), _vol("g2", lead, [A], subtitle=rest.strip())])
        scouts["open_library_subtitle"] = _openlib(
            [_ol_doc("W1", asked, None), _ol_doc("W2", lead, [A], subtitle=rest.strip())]
        )

    verdicts = {name: _verdict(scout, asked) for name, scout in scouts.items()}

    assert verdicts == dict.fromkeys(scouts, None)


@pytest.mark.parametrize(
    ("record", "asked", "refusal"),
    [
        pytest.param(
            {"title": "Cast Away: or, the Surprising Adventures", "contributors": [{"name": "Somebody Else"}]},
            "Cast Away",
            "author:",
            id="another_author",
        ),
        pytest.param(
            {"title": "Cast Away: or, the Surprising Adventures", "contributors": []},
            "Cast Away",
            "subtitle match: the record lists no author",
            id="nobody_listed",
        ),
        pytest.param(
            {
                "title": "Mistborn: or, The Well of Ascension",
                "contributors": [{"name": A}],
                "series_names": ["Mistborn"],
                "series_position": 2,
            },
            "Mistborn",
            "subtitle match: the record is a later volume",
            id="a_later_volume_still",
        ),
        pytest.param(
            {"title": "Saga; or, Volume 2", "contributors": [{"name": A}]},
            "Saga",
            "subtitle match: the two titles hold different numbers",
            id="numbers_still",
        ),
        pytest.param(
            {"title": "Wool; or, The Omnibus", "contributors": [{"name": A}]},
            "Wool",
            "derivative:",
            id="an_omnibus_still",
        ),
        pytest.param(
            {"title": "War or Peace: Volume 2", "contributors": [{"name": A}], "direct_candidate": True},
            "War",
            "title:",
            id="or_inside_the_title_is_no_cut",
        ),
    ],
)
def test_every_other_check_still_runs_on_an_or_alternative(record, asked, refusal):
    assert (rg.judge_record(record, title=asked, author=A) or "").startswith(refusal)


@pytest.mark.parametrize(
    ("record", "asked", "expected"),
    [
        pytest.param("Cast Away: or, the Surprising Adventures", "Cast Away", True, id="colon"),
        pytest.param("Twelfth Night, or What You Will", "Twelfth Night", True, id="comma"),
        pytest.param("Frankenstein; or, The Modern Prometheus", "Frankenstein", True, id="semicolon"),
        pytest.param("Orphans: Origins of the Clan", "Orphans", False, id="origins"),
        pytest.param("Mentor: Oracle of the North", "Mentor", False, id="oracle"),
        pytest.param("Tailor: Orphans of the Storm", "Tailor", False, id="a_title_ending_in_or"),
        pytest.param("Either/Or: A Fragment of Life", "Either/Or", False, id="or_in_the_asked_title"),
        pytest.param("Cast Away: or, the Surprising Adventures", "Castaways", False, id="another_lead"),
        pytest.param("Cast Away: A Tale, or the Surprising Adventures", "Cast Away", False, id="or_after_a_subtitle"),
    ],
)
def test_is_or_alternative(record, asked, expected):
    assert rg.is_or_alternative(record, asked) is expected


@pytest.mark.parametrize(
    "full",
    [
        pytest.param("Cast Away: Or Else", id="or_else"),
        pytest.param("Fear, or Love", id="fear_or_love"),
        pytest.param("Cast Away, or Cast Away: Book 2", id="a_book_label_after_the_or"),
        pytest.param("Cast Away: or, the Return, Part Two", id="a_number_word_after_the_or"),
    ],
)
def test_known_residual_the_authors_other_or_titled_book_is_accepted_beside_a_nameless_one(full):
    """KNOWN residual, named in `record_guard`: "X, or Y" by the author is taken as X's alternative
    title, so the author's OTHER book of that shape passes beside a same-titled hit that lists
    nobody, unless digits or a series named as asked say otherwise. Number words and a ": Book N"
    label pass the digits check. Pinned so a later change sees these rows move."""
    asked = full.split(",")[0].split(":")[0]

    assert _verdict(_hardcover([_hit(1, asked, [], readers=400), _hit(2, full, [A])]), asked) is None


@pytest.mark.parametrize(
    "title",
    [
        "a" + " " * 8000,
        "Cast Away:" + " " * 8000 + "or the Return",
        "Cast Away" + " ," * 4000 + " or the Return",
        "Cast Away:" + " " * 480 + "or the Return",
    ],
    ids=["spaces_past_the_cap", "spaces_after_the_cut_past_the_cap", "many_cuts", "spaces_below_the_cap"],
)
def test_a_long_run_of_whitespace_in_a_title_is_cheap_for_the_or_rule(title):
    """The "or" pattern ran on a title over `MAX_LABEL_TITLE_CHARS` as written (`strip_labels`
    leaves such a title alone): 8,000 spaces took about 0.8 seconds a call and 32,000 took 13, for
    every search hit and in the guard (PR #387 review; the class PR #317 fixed in `strip_labels`)."""
    import time

    rg.is_or_alternative("Cast Away: or, x", "Cast Away")  # the first call imports modules; not timed
    started = time.perf_counter()
    rg.is_or_alternative(title, "Cast Away")
    rg.is_or_alternative(title, "a")
    rg.judge_record({"title": title, "contributors": [{"name": A}]}, title="Cast Away", author=A)
    rg.candidate_rank(title, None, [A], asked="Cast Away", author=A)
    assert time.perf_counter() - started < 0.5
