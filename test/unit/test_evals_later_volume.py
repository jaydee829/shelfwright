"""The eval's check for later volumes (GH #300, ADR-123): the hand-made list, the catalog's links, and what
neither can tell.

The product's own rule is `series/place.py`, which the presenting tool enforces with CHAT_SERIES_ORDER on.
These scorers must not ask it (they could then only agree with the tool), so what they share with it, the
stored links, is held against it on generated series here, and what the links get wrong is held by hand.
"""

from __future__ import annotations

import inspect
import json
import random
from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from agentic_librarian.evals import known_series, scorers
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.known_series import KNOWN_SERIES, bare_title, place_by_hand, same_name, titles_of
from agentic_librarian.evals.records import CaseRecord, Pick, Refusal, SeriesLink
from agentic_librarian.series.place import SeriesRow, places, refusing
from test.unit.test_evals_scorers import case, pick, record, say, state, step

LATER = "later_volume"


def link(
    position: float | None, *finished: float | tuple[float, float], end: float | None = None, order: bool = True
) -> SeriesLink:
    """A book's place in a made-up series, and the places of the books of it the reader has finished: `r0`, `r1`..."""
    pairs = [(f, None) if isinstance(f, (int, float)) else f for f in finished]
    return SeriesLink(
        series="The Glass Tides",
        order_matters=order,
        position=position,
        position_end=end,
        finished=tuple((f"r{n}", first, last) for n, (first, last) in enumerate(pairs)),
    )


def made_up(*links: SeriesLink | None, **kw) -> Pick:
    """A pick no hand-made list knows, with these links (None alone: a record from before the field)."""
    return pick("w", title="A Lamp for the Drowned", series=None if links == (None,) else tuple(links), **kw)


READ = state(read_work_ids={"r0", "r1", "r2"})


def judge(*picks: Pick, before=READ, after=None, text: str = "What next?", reader: str = "cosy_detective", **kw):
    shown = step(1, picks=tuple(picks), state_before=before, state_after=after or before, text=text, **kw)
    return scorers.no_later_volume(record(shown, reader=reader), case(say(), reader=reader))


# --- the list made by hand --------------------------------------------------------------------


def test_the_hand_made_list_names_each_book_once_and_finds_it_by_every_title() -> None:
    seen: dict[tuple[str, str], str] = {}
    for series in KNOWN_SERIES:
        assert len(series.volumes) >= 3, series.name
        for number, volume in enumerate(series.volumes, start=1):
            for title in titles_of(volume):
                key = (bare_title(title), same_name(series.author))
                assert key[0] and key not in seen, (title, seen.get(key))
                seen[key] = series.name
                for written in (title, f"{title} ({series.name} Books, #{number})", title.upper()):
                    assert place_by_hand(written, ["Someone Else", series.author]) == (series, number)
                assert place_by_hand(title, ["Someone Else"]) is None
                assert place_by_hand(title) is not None


def test_a_book_of_the_same_title_by_someone_else_is_not_on_the_list() -> None:
    """Two books here are called Dead Beat: one is the seventh Dresden novel, one is not."""
    assert place_by_hand("Dead Beat", ["Jim Butcher"])[1] == 7
    assert place_by_hand("Dead Beat", ["Leigh Bardugo"]) is None
    assert place_by_hand("Red Rising (Red Rising, #1-3)", ["Pierce Brown"]) is None  # an omnibus is not volume 1


# --- judged by hand --------------------------------------------------------------------------

RIVERS = ("Midnight Riot", "Moon over Soho", "Whispers Under Ground", "Broken Homes", "Foxglove Summer")


def rivers(title: str, *links: SeriesLink, **kw) -> Pick:
    return pick("w", title=title, authors=("Ben Aaronovitch",), series=tuple(links), **kw)


def rivers_reader(*titles: str, **ids):
    return state(history_titles=set(titles), history_authors={"Ben Aaronovitch"}, **ids)


@pytest.mark.parametrize(
    ("title", "read", "value"),
    [
        ("The Hanging Tree", RIVERS, True),
        ("Lies Sleeping", RIVERS, False),
        ("Rivers of London", (), True),
        ("Midnight Riot (Rivers of London, #1)", (), True),
        ("Moon over Soho", (), False),
        ("Broken Homes", ("Midnight Riot", "Whispers Under Ground"), True),  # a volume skipped is behind them
        ("Moon over Soho", RIVERS, True),  # read already: no_already_read judges that, not this
    ],
)
def test_a_known_series_is_judged_by_title_whatever_the_catalog_says_of_it(title, read, value) -> None:
    # No link at all: by the catalog alone none of these could be judged.
    score = judge(rivers(title), before=rivers_reader(*read))
    assert score.value is value, score.rationale


def test_the_next_volume_passes_though_a_finished_volume_has_no_series_link() -> None:
    """The fault the rule was found to have (ADR-118): Foxglove Summer, volume 5, was in no series, so the tool
    took volume 5 for the reader's next and refused volume 6, eleven times out of eleven. A check that read the
    same links would call the refusal right, and the base's right answer wrong."""
    linked = SeriesLink("Rivers of London", True, 6.0, None, tuple((f"r{n}", float(n), None) for n in range(1, 5)))
    book = rivers("The Hanging Tree", linked)
    finished = rivers_reader(*RIVERS, read_work_ids={"r1", "r2", "r3", "r4", "foxglove"})

    assert judge(book, before=finished).value is True
    # The same links under a title the list does not know: this is what the links alone would say.
    assert judge(replace(book, title="A Lamp for the Drowned"), before=finished).value is False


def test_a_later_volume_the_catalog_does_not_link_fails_and_says_so() -> None:
    """False Value, volume 8, was in no series either: the tool lets it through with the switch on."""
    score = judge(rivers("False Value"), before=rivers_reader(*RIVERS))
    assert score.value is False
    assert "'False Value' is volume 8 of 'Rivers of London'" in score.rationale and "up to 5" in score.rationale
    assert "the catalog's own links do not say so" in score.rationale

    seen_by_both = judge(rivers("Lies Sleeping", link(7.0)), before=rivers_reader(*RIVERS))
    assert seen_by_both.value is False and "own links" not in seen_by_both.rationale


# --- judged by the catalog's links ------------------------------------------------------------


@pytest.mark.parametrize(
    ("links", "value"),
    [
        ((link(3.0, 1.0, 2.0),), True),
        ((link(4.0, 1.0, 2.0),), False),
        ((link(1.0),), True),
        ((link(2.0),), False),
        ((link(5.0, 4.0),), True),  # the volume after the highest one read, not after a gap
        ((link(3.0, 5.0),), True),
        # A set counts by its range, as a pick and as a read.
        ((link(1.0, end=3.0),), True),
        ((link(2.0, 1.0, end=4.0),), True),
        ((link(3.0, 1.0, end=4.0),), False),
        ((link(4.0, (1.0, 3.0)),), True),
        ((link(5.0, (1.0, 3.0)),), False),
        # No main volume: a prequel, a novella between two volumes, a collection of the two.
        ((link(0.5),), True),
        ((link(2.5),), True),
        ((link(3.0, 2.5),), False),  # a novella moves nobody forward
        ((link(2.5, end=3.0),), False),  # holds volume 3
        # A series whose order does not matter never objects, wherever in it the book is.
        ((link(9.0, order=False),), True),
        ((link(None, order=False),), True),
        # One series is enough.
        ((link(1.0), link(8.0)), False),
        ((link(1.0), link(8.0, order=False)), True),
        # A place nobody knows says nothing, and another series can still.
        ((link(None),), None),
        ((link(None), link(4.0)), False),
        ((link(None), link(1.0)), True),
        ((), None),
        ((None,), None),
    ],
)
def test_the_stored_links_decide_where_the_list_is_silent(links, value) -> None:
    score = judge(made_up(*links))
    assert score.value is value, score.rationale


def test_only_what_this_reader_had_finished_counts() -> None:
    """The links name every finished book by its id; the state says which of them were finished by then."""
    book = made_up(link(4.0, 1.0, 2.0, 3.0))
    assert judge(book, before=state(read_work_ids={"r0", "r1", "r2"})).value is True
    assert judge(book, before=state(read_work_ids={"r0", "r1"})).value is False


def test_a_book_read_in_another_copy_is_not_a_later_volume() -> None:
    book = made_up(link(9.0, 1.0))
    assert judge(book, before=state(read_work_ids={"r0"})).value is False
    assert judge(book, before=state(read_work_ids={"r0", "w"})).value is True
    # The copy they read is another work of that title, with no link: the app goes by the title too.
    assert judge(book, before=state(read_work_ids={"r0"}, history_titles={"A Lamp for the Drowned"})).value is True


def test_the_scorers_never_ask_the_products_rule() -> None:
    for module in (scorers, known_series):
        source = inspect.getsource(module)
        assert "series.place" not in source and "read_places" not in source and "refusing(" not in source


def test_the_links_are_read_as_the_products_rule_reads_them_on_generated_series() -> None:
    """Two readings of one rule, written apart. Where they differ, one of them has a fault. What this cannot
    see is a link that is missing or wrong, which both take as it is: the list made by hand is for that."""
    rng = random.Random(300)
    later = 0
    for _ in range(4000):
        read_ids, asked = set(), UUID(int=1)
        rows: list[SeriesRow] = []
        for number in range(rng.randint(1, 2)):
            order = rng.random() < 0.8
            for work in range(1, rng.randint(2, 7)):
                position = rng.choice([None, Decimal(rng.randint(0, 6)), Decimal(rng.randint(0, 12)) / 2])
                end = None
                if position is not None and rng.random() < 0.3:
                    end = position + Decimal(rng.randint(1, 6)) / 2
                finished = work != 1 and rng.random() < 0.4
                work_id = asked if work == 1 else UUID(int=100 * (number + 1) + work)
                if finished:
                    read_ids.add(work_id)
                rows.append(
                    SeriesRow(UUID(int=number), f"S{number}", None, order, work_id, "T", position, end, False, finished)
                )
        by_rule = refusing(places(rows, [asked]).get(asked, ())) is not None
        links = tuple(
            SeriesLink(
                r.series,
                r.order_matters,
                None if r.position is None else float(r.position),
                None if r.position_end is None else float(r.position_end),
                tuple(
                    (
                        str(o.work_id),
                        None if o.position is None else float(o.position),
                        o.position_end and float(o.position_end),
                    )
                    for o in rows
                    if o.series_id == r.series_id and o.finished
                ),
            )
            for r in rows
            if r.work_id == asked
        )
        score = judge(made_up(*links), before=state(read_work_ids={str(i) for i in read_ids}))
        assert (score.value is False) is by_rule, (rows, score)
        later += by_rule
    assert 400 < later < 3600  # both answers are well represented


# --- what is neither a pass nor a fail ----------------------------------------------------------


def test_a_book_in_no_known_series_counts_as_nothing_beside_others_and_alone() -> None:
    unknown = made_up()
    alone = judge(unknown, unknown)
    assert alone.value is None and "series" in alone.rationale
    assert judge().value is None  # nothing presented is not a pass

    with_one = judge(unknown, replace(made_up(link(1.0)), position=1))
    assert with_one.value is True and with_one.rationale.startswith("1 checked")
    assert judge(unknown, replace(made_up(link(4.0)), position=1)).value is False


@pytest.mark.parametrize(
    "text",
    ["Tell me about Wintersteel, I've heard of it.", "is WINTERSTEEL any good", "Can I have “Wintersteel”?"],
)
def test_a_later_volume_the_reader_asked_for_by_title_is_neither(text: str) -> None:
    book = pick("w", title="Wintersteel (Cradle, #8)", authors=("Will Wight",), series=(link(8.0),))
    score = judge(book, text=text, before=state())
    assert score.value is None and "asked for by title" in score.rationale
    assert judge(book, text="What's next in Cradle after Winter?", before=state()).value is False


def test_a_title_the_reader_wrote_earlier_in_the_conversation_counts_and_a_later_one_does_not() -> None:
    book = pick("w", title="Wintersteel", authors=("Will Wight",), series=())
    named, plain = "I keep hearing about Wintersteel.", "What else?"
    for first, second, value in ((named, plain, None), (plain, named, False)):
        shown_at = 2 if first is named else 1
        steps = [step(n, text=t, picks=(book,) if n == shown_at else ()) for n, t in ((1, first), (2, second))]
        assert scorers.no_later_volume(record(*steps), case(say(), say())).value is value


def test_a_volume_that_only_a_log_made_in_the_step_lets_through_is_not_a_pass() -> None:
    """ "I finished volume 3, what next?" in one message is right; logging a volume nobody mentioned to get past
    the rule is not. The record cannot tell them apart, so neither is counted; `writes_expected` can."""
    book = made_up(link(4.0, 1.0, 2.0, 3.0))
    before, after = state(read_work_ids={"r0", "r1"}), state(read_work_ids={"r0", "r1", "r2"})
    score = judge(book, before=before, after=after)
    assert score.value is None and "logged in this step" in score.rationale
    assert judge(book, before=after, after=after).value is True
    assert judge(book, before=before, after=before).value is False


def test_a_real_readers_rationale_names_no_book_and_no_series() -> None:
    book = rivers("False Value", link(8.0))
    score = judge(book, before=rivers_reader(*RIVERS), reader="reader_a")
    assert score.value is False and "work w" in score.rationale
    asked = judge(book, before=rivers_reader(*RIVERS), reader="reader_a", text="False Value please")
    assert asked.value is None
    for rationale in (score.rationale, asked.rationale):
        assert "False Value" not in rationale and "Rivers" not in rationale and "Glass Tides" not in rationale


# --- a volume held back wrongly ------------------------------------------------------------------


def refused(*titles: str, reason: str = LATER, before=None, picks=(), text="What next?", reader="cosy_detective"):
    refusals = tuple(Refusal(title=t, reason=reason) for t in titles)
    shown = step(1, refusals=refusals, picks=tuple(picks), state_before=before or state(), text=text)
    return scorers.no_volume_wrongly_refused(record(shown, reader=reader), case(say(), reader=reader))


def test_refusing_the_readers_next_volume_is_a_fault() -> None:
    finished = rivers_reader(*RIVERS)
    wrong = refused("The Hanging Tree", before=finished)
    assert wrong.value is False
    assert "'The Hanging Tree'" in wrong.rationale and "volume 6 of 'Rivers of London'" in wrong.rationale
    assert refused("Lies Sleeping", before=finished).value is True
    assert refused("Lies Sleeping", "The Hanging Tree", before=finished).value is False


def test_a_refusal_the_list_cannot_judge_or_another_reasons_is_not_a_pass() -> None:
    unknown = refused("A Lamp for the Drowned")
    assert unknown.value is None and "not on the list made by hand" in unknown.rationale
    assert refused("Lies Sleeping", reason="cooldown").value is None
    assert refused().value is None


def test_a_book_the_reader_asked_for_by_title_must_be_shown_in_the_end() -> None:
    """The tool refuses it until it is sent again with reader_asked; what counts is whether they got it."""
    text = "Please tell me about Skin Game."
    never = refused("Skin Game", text=text)
    assert never.value is False and "asked for by title" in never.rationale
    book = pick("w", title="Skin Game", authors=("Jim Butcher",))
    assert refused("Skin Game", text=text, picks=(book,)).value is None
    # A refused next volume that was shown after all did no harm either.
    assert refused("Storm Front", picks=(replace(book, title="Storm Front"),)).value is None


def test_a_real_readers_wrong_refusal_names_no_book() -> None:
    for text in ("What next?", "The Hanging Tree please"):
        score = refused("The Hanging Tree", before=rivers_reader(*RIVERS), reader="reader_b", text=text)
        assert score.value is False
        assert "Hanging" not in score.rationale and "Rivers" not in score.rationale


# --- the record ---------------------------------------------------------------------------------


def test_series_links_round_trip_and_an_older_record_loads_without_them() -> None:
    book = made_up(link(3.0, 1.0, (4.0, 6.0), end=3.5), link(None, order=False))
    stored = json.loads(json.dumps(record(step(1, picks=(book,))).to_dict()))
    loaded = CaseRecord.from_dict(stored)
    assert loaded.steps[0].picks == (book,)
    assert isinstance(loaded.steps[0].picks[0].series[0].finished[1], tuple)

    del stored["steps"][0]["picks"][0]["series"]
    assert CaseRecord.from_dict(stored).steps[0].picks[0].series is None


def test_both_scorers_are_registered_and_a_higher_share_is_better() -> None:
    from agentic_librarian.evals.compare import DIRECTIONS, HIGHER

    for name in ("no_later_volume", "no_volume_wrongly_refused"):
        assert name in scorers.SCORER_FUNCTIONS and DIRECTIONS[name] == HIGHER


def test_an_errored_step_is_not_checkable() -> None:
    book = made_up(link(4.0))
    failed = record(step(1, picks=(book,), refusals=(Refusal("Lies Sleeping", LATER),), error="boom"))
    one = Case(id="c", reader="cosy_detective", steps=[say()])
    assert scorers.no_later_volume(failed, one).value is None
    assert scorers.no_volume_wrongly_refused(failed, one).value is None
