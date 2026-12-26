"""The GH #230 "rebuild a work's details" tool, without a database.

Planning and the safeguard on in-memory catalogs and recorded answers; the report's hash and
its refusals; the checkpoint; the asking with fake scouts (one source at a time, paced, a
failure never read as "no record"); that the dry run's scouts are the three catalog sources
and nothing that can call a model; the apply's statements compiled for Postgres; and the
queue's schedule. The real round trip against Postgres (dry run, apply, drift refusals,
queue) is test/integration/test_work_rebuild_db.py.

Every book and person here is invented."""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import report_store
from agentic_librarian.etl import work_rebuild as wr
from agentic_librarian.etl.merge_repair import PlanError, RepairRefusedError, ReportError
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import LLMScout
from test.work_rebuild_fakes import FakeGoogle, FakeHardcover, FakeOpenLibrary


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


W_GALE, W_HARBOR, W_EMPTY = uid(901), uid(902), uid(903)
A_ELLISON, A_VALE, A_PRESS, A_DRAWER = uid(1), uid(2), uid(3), uid(4)
E_EBOOK, E_AUDIO, E_NEW = uid(501), uid(502), uid(503)
N_REEVE = uid(601)
T_ONE, T_TWO = uid(701), uid(702)

# The work as stored: the right title and (repaired) Author credit, the other book's details.
WRONG = wr.Details(
    year=1986,
    description="A sweeping saga of a merchant prince in the Far East.",
    genres=("historical-fiction", "adventure"),
    moods=("tense",),
)


def edition(edition_id: str, fmt: str, **overrides) -> wr.EditionRow:
    values = {
        "edition_id": edition_id,
        "format": fmt,
        "isbn_13": "9780000000001" if fmt == "ebook" else None,
        "page_count": 1200 if fmt == "ebook" else None,
        "audio_minutes": 3000 if fmt == "audiobook" else None,
        "publication_date": "1986-11-01",
        "narrators": ((N_REEVE, "Dana Reeve"),) if fmt == "audiobook" else (),
    }
    values.update(overrides)
    return wr.EditionRow(**values)


def work(**overrides) -> wr.WorkRow:
    values = {
        "work_id": W_GALE,
        "title": "The Invented Gale",
        "details": WRONG,
        "deep_enriched_at": "2026-07-01T00:00:00+00:00",
        "contributors": ((A_ELLISON, "Mara Ellison", "Author"),),
        "editions": (edition(E_EBOOK, "ebook"), edition(E_AUDIO, "audiobook")),
        "tropes": (
            (T_ONE, "Merchant Prince", "approved", 0.9, "He trades in silk."),
            (T_TWO, "Clash of Empires", "proposed", 0.7, None),
        ),
        "style_links": 4,
        "style_record": "tagged",
        "style_fingerprint": "f00d",
        "survivors": {"reading_history": 2, "to_read": 1, "suggestions": 1, "import_rows": 1, "series_links": 1},
    }
    values.update(overrides)
    return wr.WorkRow(**values)


def catalog(*works: wr.WorkRow) -> wr.Catalog:
    return wr.Catalog(works={w.work_id: w for w in works})


def hardcover_record(**overrides) -> dict:
    record = {
        "title": "The Invented Gale",
        "contributors": [{"name": "Mara Ellison", "role": "Author"}],
        "genres": ["history", "nonfiction"],
        "moods": ["informative"],
        "description": "A history of the winter storm of 1777 and the army that weathered it.",
        "original_publication_date": "2004-05-01",
        "hardcover_book_id": 4242,
        "direct_candidate": True,
    }
    record.update(overrides)
    return record


def google_record(**overrides) -> dict:
    record = {
        "title": "The Invented Gale",
        "contributors": [{"name": "Mara Ellison", "role": "Author"}],
        "genres": ["History / Military"],
        "description": "Google's shorter blurb.",
        "published_date": "2004",
        "direct_candidate": True,
    }
    record.update(overrides)
    return record


def answer_for(target: wr.WorkRow, by_credit: dict[str, dict[str, object]] | None = None, **overrides) -> wr.Answer:
    """A recorded answer. `by_credit` maps a credit to {source: record dict | None | "failed"}."""
    if by_credit is None:
        by_credit = {"Mara Ellison": {wr.HARDCOVER: hardcover_record(), wr.GOOGLE_BOOKS: google_record()}}
    credits = []
    for credit, sources in by_credit.items():
        answers = {}
        for source in wr.SOURCES:
            given = sources.get(source)
            if given == "failed":
                answers[source] = wr.SourceAnswer(wr.FAILED, detail="HTTP 503")
            elif given is None:
                answers[source] = wr.SourceAnswer(wr.NO_RECORD)
            else:
                answers[source] = wr.SourceAnswer(wr.RECORD, record=wr.trim_record(given))
        credits.append(wr.CreditAnswer(credit, answers))
    values = {
        "work_id": target.work_id,
        "title": target.title,
        "credits": tuple(target.authors[: wr.MAX_CREDITS]),
        "by_credit": tuple(credits),
        "requests": {wr.HARDCOVER: 2, wr.GOOGLE_BOOKS: 1, wr.OPEN_LIBRARY: 2},
        "asked_at": "2026-12-25T12:00:00+00:00",
    }
    values.update(overrides)
    return wr.Answer(**values)


def plan_of(target: wr.WorkRow, answer: wr.Answer | None = None, *others: wr.WorkRow) -> wr.Plan:
    answers = () if answer is None else (answer,)
    return wr.plan_rebuild(
        catalog(target, *others),
        wr.PlanInputs(work_ids=tuple(sorted([target.work_id, *(o.work_id for o in others)])), answers=answers),
    )


def section(plan: wr.Plan, work_id: str) -> dict:
    return next(item for item in plan.sections if item["work_id"] == work_id)


def ops(plan: wr.Plan, name: str) -> list[tuple]:
    return sorted(token for token in plan.operations() if token[0] == name)


# --- planning: a work found under its author --------------------------------------------------------


def test_a_work_found_under_its_author_is_planned_with_the_fresh_record_merged_as_the_app_merges():
    target = work()
    plan = plan_of(target, answer_for(target))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.REBUILD
    assert entry["chosen_credit"] == "Mara Ellison"
    assert entry["sources_behind_it"] == [wr.HARDCOVER, wr.GOOGLE_BOOKS]
    new = plan.rebuilds[W_GALE]
    # Hardcover first for the description and the year; genres are the union of every source
    # behind the credit, cleaned as persist cleans them.
    assert new.year == 2004
    assert new.description == hardcover_record()["description"]
    assert new.genres == tuple(sorted(wr.clean_genres(["history", "nonfiction", "History / Military"])))
    assert new.moods == tuple(sorted(wr.clean_moods(["informative"])))
    side = entry["details"]
    assert side["year"] == {"now": 1986, "new": 2004}
    assert side["description"]["now"] == WRONG.description


def test_a_rebuild_plans_every_operation_the_apply_promises_and_names_what_it_deletes():
    target = work()
    plan = plan_of(target, answer_for(target))
    names = {token[0] for token in plan.operations()}
    assert names == {
        wr.SET_DETAILS,
        wr.KEEP_CONTRIBUTORS,
        wr.DELETE_TROPE_LINKS,
        wr.DELETE_WORK_STYLE,
        wr.RESET_DEEP_PASS,
        wr.CLEAR_EDITION,
        wr.RECOMPUTE_AUTHOR_PROFILE,
    }
    assert [token[1] for token in ops(plan, wr.CLEAR_EDITION)] == [E_EBOOK, E_AUDIO]
    assert ops(plan, wr.RECOMPUTE_AUTHOR_PROFILE) == [(wr.RECOMPUTE_AUTHOR_PROFILE, A_ELLISON)]
    deleted = section(plan, W_GALE)["deleted"]
    assert deleted == {
        "trope_links": 2,
        "work_style_tag_links": 4,
        "work_scout_record": True,
        "edition_style_tag_links": 0,
        "edition_scout_records": 0,
        "narrator_links": 1,
    }
    kept = section(plan, W_GALE)["kept"]
    assert kept["editions"] == 2 and kept["reading_history"] == 2 and kept["series_links"] == 1


def test_an_edition_with_style_rows_gets_its_own_delete_and_the_count_says_so():
    target = work(
        editions=(
            edition(E_EBOOK, "ebook"),
            edition(E_AUDIO, "audiobook", style_links=3, style_record="tagged", style_fingerprint="beef"),
        )
    )
    plan = plan_of(target, answer_for(target))
    assert ops(plan, wr.DELETE_EDITION_STYLE) == [(wr.DELETE_EDITION_STYLE, E_AUDIO, "3", "tagged", "beef")]
    assert section(plan, W_GALE)["deleted"]["edition_style_tag_links"] == 3
    assert section(plan, W_GALE)["deleted"]["edition_scout_records"] == 1


def test_a_work_with_no_style_rows_recomputes_no_author_profile():
    target = work(style_links=0, style_record=None, style_fingerprint="")
    plan = plan_of(target, answer_for(target))
    assert ops(plan, wr.DELETE_WORK_STYLE) == []
    assert ops(plan, wr.RECOMPUTE_AUTHOR_PROFILE) == []


def test_a_field_the_fresh_record_does_not_have_is_cleared_and_listed():
    target = work()
    record = hardcover_record(moods=[], original_publication_date=None)
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: record}}))
    new = plan.rebuilds[W_GALE]
    assert new.year is None and new.moods == ()
    assert section(plan, W_GALE)["details"]["cleared"] == ["year", "moods"]


def test_the_record_s_isbn_is_never_carried_and_no_isbn_is_looked_up(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the plan must not look an ISBN up")

    monkeypatch.setattr(wr, "cross_check", refuse, raising=False)
    from agentic_librarian.scouts import isbn_check

    monkeypatch.setattr(isbn_check, "cross_check", refuse)
    target = work()
    raw = hardcover_record(isbn_13="9781111111111", page_count=400, publication_date="2004-05-01")
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: raw}}))
    recorded = plan.inputs.answers[0].by_credit[0].sources[wr.HARDCOVER].record
    assert "isbn_13" not in recorded and "page_count" not in recorded and "publication_date" not in recorded
    assert section(plan, W_GALE)["class"] == wr.REBUILD


# --- the safeguard: found under the right author, or left as it is ----------------------------------


@pytest.mark.parametrize(
    "sources, reason_part",
    [
        ({}, "no source has a record"),
        # The other book: same title, another author. The guard refuses it.
        (
            {wr.HARDCOVER: hardcover_record(contributors=[{"name": "Corin Vale", "role": "Author"}])},
            "none of the record's contributors is the author",
        ),
        # A record that lists nobody: the guard accepts a direct title match, but nothing on it
        # confirms the credit, so it is not "found under the right author".
        ({wr.HARDCOVER: hardcover_record(contributors=[])}, "lists no contributor"),
    ],
)
def test_a_work_no_accepted_source_lists_under_its_credit_is_not_found_and_left_alone(sources, reason_part):
    target = work()
    plan = plan_of(target, answer_for(target, {"Mara Ellison": sources}))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.NOT_FOUND
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.NOT_FOUND)]
    assert W_GALE not in plan.rebuilds
    assert reason_part in json.dumps(entry)


def test_a_source_that_failed_under_any_credit_plans_nothing_for_the_work():
    target = work()
    sources = {wr.HARDCOVER: hardcover_record(), wr.OPEN_LIBRARY: "failed"}
    plan = plan_of(target, answer_for(target, {"Mara Ellison": sources}))
    assert section(plan, W_GALE)["class"] == wr.SOURCE_FAILED
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.SOURCE_FAILED)]


def test_two_credits_that_lead_to_two_different_hardcover_books_are_ambiguous():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_VALE, "Corin Vale", "Author")))
    answer = answer_for(
        target,
        {
            "Corin Vale": {
                wr.HARDCOVER: hardcover_record(
                    contributors=[{"name": "Corin Vale", "role": "Author"}], hardcover_book_id=9999
                )
            },
            "Mara Ellison": {wr.HARDCOVER: hardcover_record()},
        },
    )
    plan = plan_of(target, answer)
    assert section(plan, W_GALE)["class"] == wr.AMBIGUOUS
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.AMBIGUOUS)]


def test_co_authors_found_as_one_book_choose_the_credit_more_sources_stand_behind():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_VALE, "Corin Vale", "Author")))
    both = [{"name": "Corin Vale", "role": "Author"}, {"name": "Mara Ellison", "role": "Author"}]
    answer = answer_for(
        target,
        {
            "Corin Vale": {wr.HARDCOVER: hardcover_record(contributors=both)},
            "Mara Ellison": {
                wr.HARDCOVER: hardcover_record(contributors=both),
                wr.GOOGLE_BOOKS: google_record(contributors=both),
            },
        },
    )
    plan = plan_of(target, answer)
    assert section(plan, W_GALE)["chosen_credit"] == "Mara Ellison"


def test_between_credits_with_equal_backing_the_earlier_name_is_chosen():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_VALE, "Corin Vale", "Author")))
    both = [{"name": "Corin Vale", "role": "Author"}, {"name": "Mara Ellison", "role": "Author"}]
    answer = answer_for(
        target,
        {
            "Corin Vale": {wr.HARDCOVER: hardcover_record(contributors=both)},
            "Mara Ellison": {wr.HARDCOVER: hardcover_record(contributors=both)},
        },
    )
    assert section(plan_of(target, answer), W_GALE)["chosen_credit"] == "Corin Vale"


def test_a_fresh_record_with_no_details_at_all_leaves_the_work_alone():
    target = work()
    empty = hardcover_record(genres=[], moods=[], description="", original_publication_date=None)
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: empty}}))
    assert section(plan, W_GALE)["class"] == wr.FRESH_RECORD_EMPTY
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.FRESH_RECORD_EMPTY)]


def test_a_work_whose_details_already_equal_the_fresh_record_is_left_alone():
    first = plan_of(work(), answer_for(work()))
    rebuilt = work(details=first.rebuilds[W_GALE])
    plan = plan_of(rebuilt, answer_for(rebuilt))
    assert section(plan, W_GALE)["class"] == wr.ALREADY_MATCHES
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.ALREADY_MATCHES)]


def test_a_difference_in_one_genre_is_a_rebuild():
    first = plan_of(work(), answer_for(work()))
    close = first.rebuilds[W_GALE]
    rebuilt = work(details=replace(close, genres=(*close.genres, "romance")))
    assert section(plan_of(rebuilt, answer_for(rebuilt)), W_GALE)["class"] == wr.REBUILD


def test_a_work_with_no_author_credit_is_never_asked_about_and_is_left_alone():
    target = work(contributors=((A_DRAWER, "Ink Drawer", "Illustrator"),))
    plan = plan_of(target)
    assert section(plan, W_GALE)["class"] == wr.NO_AUTHOR_CREDIT
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.NO_AUTHOR_CREDIT)]


@pytest.mark.parametrize(
    "change",
    [
        {"title": "The Invented Gale (Revised)"},
        {"contributors": ((A_ELLISON, "Mara Ellison", "Author"), (A_VALE, "Corin Vale", "Author"))},
    ],
)
def test_an_answer_recorded_for_another_title_or_other_credits_is_stale(change):
    asked = work()
    answer = answer_for(asked)
    plan = plan_of(work(**change), answer)
    assert section(plan, W_GALE)["class"] == wr.STALE_ANSWER


def test_a_named_work_with_no_answer_is_not_asked():
    plan = plan_of(work())
    assert section(plan, W_GALE)["class"] == wr.NOT_ASKED


def test_a_named_work_that_is_gone_is_listed_and_planned_as_gone():
    plan = wr.plan_rebuild(catalog(), wr.PlanInputs(work_ids=(W_GALE,), answers=()))
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.WORK_GONE)]


def test_the_author_credits_are_never_changed_and_differences_are_report_only():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_DRAWER, "Ink Drawer", "Illustrator")))
    record = hardcover_record(
        contributors=[{"name": "Mara Ellison", "role": "Author"}, {"name": "Kit Mapmaker", "role": "Cartographer"}]
    )
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: record}}))
    assert not any("link" in token[0] and token[0] != wr.DELETE_TROPE_LINKS for token in plan.operations())
    [diff] = plan.report_only["contributor_differences"]
    assert diff["stored_not_on_record"] == [
        {
            "author_id": A_DRAWER,
            "name": "Ink Drawer",
            "role": "Illustrator",
            "remove_line": f"{W_GALE} {A_DRAWER} Illustrator",
        }
    ]
    assert diff["on_record_not_stored"] == [{"name": "Kit Mapmaker", "role": "Cartographer"}]


def test_a_work_with_series_links_is_listed_for_review_because_they_are_kept():
    target = work()
    plan = plan_of(target, answer_for(target))
    assert plan.report_only["series_links_kept"] == [{"work_id": W_GALE, "title": target.title, "series_links": 1}]


# --- drift: every change to what the report reviewed changes the plan --------------------------------


def _with_new_edition(w: wr.WorkRow) -> wr.WorkRow:
    return replace(w, editions=(*w.editions, edition(E_NEW, "paperback", isbn_13=None, page_count=None)))


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda w: replace(w, details=replace(w.details, year=1987)), id="a field changed"),
        pytest.param(
            lambda w: replace(w, contributors=(*w.contributors, (A_PRESS, "Some Press", "Editor"))),
            id="a contributor added",
        ),
        pytest.param(_with_new_edition, id="an edition added"),
        pytest.param(
            lambda w: replace(w, tropes=(*w.tropes, (uid(703), "Storm", "approved", 1.0, None))), id="a trope added"
        ),
        pytest.param(
            lambda w: replace(
                w, editions=(replace(w.editions[0], narrators=((N_REEVE, "Dana Reeve"),)), w.editions[1])
            ),
            id="a narrator linked",
        ),
        pytest.param(lambda w: replace(w, style_fingerprint="0ther"), id="a style re-scout"),
        pytest.param(lambda w: replace(w, deep_enriched_at="2026-12-26T00:00:00+00:00"), id="a deep pass ran"),
    ],
)
def test_any_change_to_what_was_reviewed_changes_the_operations(mutate):
    base = work()
    answer = answer_for(base)
    reviewed = set(plan_of(base, answer).operations())
    now = set(plan_of(mutate(base), answer).operations())
    assert reviewed != now


def test_the_plan_is_the_same_for_the_same_catalog_and_answers():
    target = work()
    first, second = plan_of(target, answer_for(target)), plan_of(target, answer_for(target))
    assert first.operations() == second.operations()
    assert wr.plan_sha256(first.inputs, first.operations()) == wr.plan_sha256(second.inputs, second.operations())


# --- the report ------------------------------------------------------------------------------------


def _report(plan: wr.Plan) -> str:
    return wr.serialize_report(plan, generated_at="2026-12-25T12:00:00+00:00", database="localhost:5432/test")


def test_the_report_round_trips_to_the_same_inputs_and_operations():
    target = work()
    plan = plan_of(target, answer_for(target))
    parsed = wr.parse_report(_report(plan))
    assert parsed.inputs == plan.inputs
    assert list(parsed.operations) == plan.operations()
    assert parsed.database == "localhost:5432/test"


def test_the_report_states_every_class_and_holds_counts_of_readers_only():
    target = work()
    payload = json.loads(_report(plan_of(target, answer_for(target))))
    assert set(payload["classes"]) == set(wr.CLASSES)
    assert payload["summary"]["by_class"][wr.REBUILD] == 1
    assert payload["summary"]["trope_links_deleted"] == 2
    assert payload["summary"]["narrator_links_deleted"] == 1
    for key in ("user_id", "email", "display_name"):
        assert key not in json.dumps(payload)


def _edit_answer(payload):
    payload["inputs"]["answers"][0]["by_credit"][0]["sources"][wr.HARDCOVER]["record"]["description"] = "edited"


def _drop_operation(payload):
    payload["operations"].pop()
    payload["summary"]["operations"] -= 1


def _add_work(payload):
    payload["inputs"]["work_ids"].append(uid(999))


@pytest.mark.parametrize(
    "damage, message",
    [
        (_edit_answer, "edited after it was written"),
        (_drop_operation, "edited after it was written"),
        (_add_work, "edited after it was written"),
        (lambda p: p.update(tool="series-links-backfill-300"), "not a work-rebuild report"),
        (lambda p: p.update(format_version=99), "unsupported report format version"),
    ],
)
def test_parse_refuses_a_report_that_is_not_one_or_was_edited(damage, message):
    target = work()
    payload = json.loads(_report(plan_of(target, answer_for(target))))
    damage(payload)
    with pytest.raises(ReportError, match=message):
        wr.parse_report(json.dumps(payload))


# --- the input file ---------------------------------------------------------------------------------


def test_the_works_file_takes_one_work_id_a_line_with_comments():
    text = f"# the seventeen\n{W_GALE}  # The Invented Gale\n\n{W_HARBOR}\n"
    assert wr.parse_works_file(text) == ((W_GALE, W_HARBOR), ())


@pytest.mark.parametrize(
    "text, message",
    [
        (f"{W_GALE}\n{W_GALE}\n", "more than once"),
        ("not-a-uuid\n", "not a UUID"),
        (f"{W_GALE} Mara Ellison\n", "only a work id"),
        ("# nothing here\n", "names no work"),
    ],
)
def test_the_works_file_refuses_what_it_cannot_read(text, message):
    with pytest.raises(PlanError, match=message):
        wr.parse_works_file(text)


def test_the_works_file_refuses_more_works_than_the_limit():
    text = "\n".join(uid(10_000 + n) for n in range(wr.MAX_WORKS + 1))
    with pytest.raises(PlanError, match="at most"):
        wr.parse_works_file(text)


# --- the checkpoint ---------------------------------------------------------------------------------


def test_a_kept_answer_is_reused_only_for_the_same_title_and_credits(tmp_path):
    path = tmp_path / "answers.jsonl"
    target = work()
    checkpoint = wr.Checkpoint.open(str(path), "db-a")
    checkpoint.add(answer_for(target))
    again = wr.Checkpoint.open(str(path), "db-a")
    assert again.reusable(target) == answer_for(target)
    assert again.reusable(work(title="Another Title")) is None
    assert again.latest(W_GALE) == answer_for(target)


def test_a_failed_answer_is_kept_for_the_report_but_asked_again(tmp_path):
    path = tmp_path / "answers.jsonl"
    target = work()
    failed = answer_for(target, {"Mara Ellison": {wr.HARDCOVER: "failed"}})
    checkpoint = wr.Checkpoint.open(str(path), "db-a")
    checkpoint.add(failed)
    again = wr.Checkpoint.open(str(path), "db-a")
    assert again.reusable(target) is None
    assert again.latest(W_GALE) == failed


def test_a_checkpoint_of_another_database_is_refused_unless_accepted(tmp_path):
    path = tmp_path / "answers.jsonl"
    wr.Checkpoint.open(str(path), "rehearsal-db").add(answer_for(work()))
    with pytest.raises(RepairRefusedError, match="accept-checkpoint-database"):
        wr.Checkpoint.open(str(path), "prod-db")
    accepted = wr.Checkpoint.open(str(path), "prod-db", accept_database="rehearsal-db")
    assert accepted.reusable(work()) is not None


def test_a_torn_last_line_is_cut_off_and_that_work_is_asked_again(tmp_path):
    path = tmp_path / "answers.jsonl"
    checkpoint = wr.Checkpoint.open(str(path), "db-a")
    checkpoint.add(answer_for(work()))
    with path.open("ab") as handle:
        handle.write(b'{"work_id": "00000000-0000-4000-8000-0000000009')
    again = wr.Checkpoint.open(str(path), "db-a")
    assert again.reusable(work()) is not None
    assert path.read_bytes().endswith(b"\n")


def test_a_checkpoint_that_must_be_written_is_a_local_file():
    with pytest.raises(RepairRefusedError, match="local file"):
        wr.Checkpoint.open("gs://bucket/answers.jsonl", "db-a")


# --- asking: one source at a time, paced, and a failure is never "no record" ------------------------


class Clock:
    def __init__(self):
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _ask(target, scouts, clock=None, **kwargs):
    clock = clock or Clock()
    got: list[wr.Answer] = []
    outcome = wr.ask_all(
        {target.work_id: target},
        scouts,
        on_answer=got.append,
        sleep=clock.sleep,
        clock=clock,
        now=lambda: "2026-12-25T12:00:00+00:00",
        progress=lambda line: None,
        **kwargs,
    )
    return got, outcome


def test_each_source_is_asked_once_under_each_credit_and_the_record_is_kept_without_edition_details():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_VALE, "Corin Vale", "Author")))
    hardcover = FakeHardcover({"Mara Ellison": hardcover_record(isbn_13="9781111111111", page_count=300)})
    scouts = [hardcover, FakeGoogle({"Mara Ellison": google_record()}), FakeOpenLibrary({})]
    [answer], outcome = _ask(target, scouts)
    assert hardcover.asked == [
        ("The Invented Gale", "Corin Vale", wr.ASK_FORMAT),
        ("The Invented Gale", "Mara Ellison", wr.ASK_FORMAT),
    ]
    assert answer.credits == ("Corin Vale", "Mara Ellison")
    ellison = answer.by_credit[1]
    assert ellison.sources[wr.HARDCOVER].status == wr.RECORD
    assert "isbn_13" not in ellison.sources[wr.HARDCOVER].record
    assert ellison.sources[wr.OPEN_LIBRARY].status == wr.NO_RECORD
    assert answer.requests == {wr.HARDCOVER: 3, wr.GOOGLE_BOOKS: 2, wr.OPEN_LIBRARY: 2}
    assert outcome.requests == 3 and outcome.stopped is None


@pytest.mark.parametrize(
    "scouts",
    [
        pytest.param(
            lambda: [
                FakeHardcover({"Mara Ellison": SourceUnavailableError("no answer")}),
                FakeGoogle({}),
                FakeOpenLibrary({}),
            ],
            id="hardcover did not answer",
        ),
        pytest.param(
            lambda: [
                FakeHardcover({"Mara Ellison": hardcover_record()}),
                FakeGoogle({}, status=429),
                FakeOpenLibrary({}),
            ],
            id="google books answered 429",
        ),
        pytest.param(
            lambda: [
                FakeHardcover({"Mara Ellison": hardcover_record()}),
                FakeGoogle({}),
                FakeOpenLibrary({}, fail=True),
            ],
            id="open library failed",
        ),
    ],
)
def test_a_source_that_did_not_answer_is_recorded_as_failed_never_as_no_record(scouts):
    [answer], _outcome = _ask(work(), scouts())
    assert answer.failed
    assert wr.FAILED in {source.status for source in answer.by_credit[0].sources.values()}


def test_hardcover_requests_are_spaced_by_the_interval():
    clock = Clock()
    scouts = [FakeHardcover({"Mara Ellison": hardcover_record()}), FakeGoogle({}), FakeOpenLibrary({})]
    _ask(work(), scouts, clock=clock, interval=1.5)
    assert clock.slept == [1.5]


def test_the_asking_stops_before_a_work_that_could_pass_the_request_budget():
    scouts = [FakeHardcover({}), FakeGoogle({}), FakeOpenLibrary({})]
    got, outcome = _ask(work(), scouts, max_requests=wr.WORST_HARDCOVER_REQUESTS_PER_CREDIT - 1)
    assert got == [] and "budget" in outcome.stopped


def test_the_asking_stops_after_works_in_a_row_failed():
    works = {uid(800 + n): work(work_id=uid(800 + n)) for n in range(5)}
    scouts = [FakeHardcover({"Mara Ellison": SourceUnavailableError("401")}), FakeGoogle({}), FakeOpenLibrary({})]
    got: list[wr.Answer] = []
    clock = Clock()
    outcome = wr.ask_all(
        works,
        scouts,
        on_answer=got.append,
        sleep=clock.sleep,
        clock=clock,
        stop_after_failures=3,
        progress=lambda line: None,
    )
    assert len(got) == 3 and "in a row" in outcome.stopped


def test_the_dry_run_s_scouts_are_the_three_catalog_sources_and_nothing_that_calls_a_model(monkeypatch):
    from agentic_librarian.scouts import grounded_llm

    def refuse(*args, **kwargs):
        raise AssertionError("the dry run must not build a model client")

    monkeypatch.setattr(grounded_llm.GroundedLLM, "__init__", refuse)
    scouts = wr.catalog_scouts()
    assert [type(scout).__name__ for scout in scouts] == list(wr.SOURCES)
    assert all(scout.catalog_record and not isinstance(scout, LLMScout) for scout in scouts)


def test_asking_refuses_a_source_that_is_not_one_of_the_three():
    class Model:
        catalog_record = False
        source_name = "DirectKnowledgeScout"

    with pytest.raises(RepairRefusedError, match="not one of"):
        _ask(work(), [Model()])


# --- the apply's statements -------------------------------------------------------------------------


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": False}))


def test_the_details_update_sets_the_four_fields_and_clears_the_deep_pass_stamp():
    sql = _sql(wr.details_update(W_GALE, wr.Details(2004, "d", ("history",), ())))
    assert sql.startswith("UPDATE works SET")
    for column in ("original_publication_year", "description", "genres", "moods", "deep_enriched_at"):
        assert column in sql
    assert "title" not in sql.split("WHERE")[0]


def test_the_edition_update_clears_isbn_pages_length_and_date_and_nothing_else():
    sql = _sql(wr.edition_clear(E_EBOOK, W_GALE))
    set_part = sql.split("WHERE")[0]
    for column in ("isbn_13", "page_count", "audio_minutes", "publication_date"):
        assert column in set_part
    assert "format" not in set_part and "work_id" not in set_part
    assert "editions.work_id" in sql.split("WHERE")[1]


def test_the_apply_locks_the_tables_the_deep_pass_and_the_fill_write():
    assert "work_contributors, work_tropes, editions, edition_narrators" in wr.LOCK_TABLES.text
    assert "SHARE ROW EXCLUSIVE" in wr.LOCK_TABLES.text


def test_every_catalog_read_names_its_columns():
    for name, statement in wr.catalog_statements([W_GALE]).items():
        sql = _sql(statement)
        assert sql.startswith("SELECT") and "*" not in sql.split("FROM")[0], name


# --- the queue's schedule ---------------------------------------------------------------------------


def test_fills_are_scheduled_first_and_deep_passes_after_the_last_fill_and_the_delay():
    start = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    fills = [wr.DueFill(W_GALE, E_EBOOK, "ebook"), wr.DueFill(W_GALE, E_AUDIO, "audiobook")]
    deep = [wr.DueDeepPass(W_GALE), wr.DueDeepPass(W_HARBOR)]
    schedule = wr.schedule(start, fills, deep, fill_interval=30, deep_delay=600, deep_interval=60)
    assert [when for _task, when in schedule] == [
        start,
        start + timedelta(seconds=30),
        start + timedelta(seconds=630),
        start + timedelta(seconds=690),
    ]
    assert [type(task).__name__ for task, _when in schedule] == ["DueFill", "DueFill", "DueDeepPass", "DueDeepPass"]


def test_with_no_fill_the_first_deep_pass_still_waits_the_delay():
    start = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    schedule = wr.schedule(start, [], [wr.DueDeepPass(W_GALE)], fill_interval=30, deep_delay=600, deep_interval=60)
    assert schedule == [(wr.DueDeepPass(W_GALE), start + timedelta(seconds=600))]


def _state(**overrides) -> wr.QueueState:
    rebuilt = plan_of(work(), answer_for(work()))
    new = rebuilt.rebuilds[W_GALE]
    values = {
        "details": {W_GALE: new.fingerprint()},
        "deep_enriched_at": {W_GALE: None},
        "real_trope_links": {W_GALE: 0},
        "editions": {
            E_EBOOK: wr.EditionNow(W_GALE, "ebook", True),
            E_AUDIO: wr.EditionNow(W_GALE, "audiobook", True),
        },
    }
    values.update(overrides)
    return wr.QueueState(**values)


def _rebuilt_tokens() -> list[tuple]:
    return plan_of(work(), answer_for(work())).operations()


def test_after_an_apply_every_cleared_edition_gets_a_fill_and_the_work_a_deep_pass():
    queue = wr.plan_queue(_rebuilt_tokens(), _state())
    assert queue.fills == [wr.DueFill(W_GALE, E_EBOOK, "ebook"), wr.DueFill(W_GALE, E_AUDIO, "audiobook")]
    assert queue.deep_passes == [wr.DueDeepPass(W_GALE)]
    assert queue.skipped == [] and queue.notes == []


@pytest.mark.parametrize(
    "overrides, skipped_part",
    [
        ({"deep_enriched_at": {W_GALE: "2026-12-26T00:00:00+00:00"}}, "deep pass has completed"),
        ({"real_trope_links": {W_GALE: 3}}, "has real trope links"),
    ],
)
def test_a_work_with_a_deep_pass_stamp_or_a_real_trope_gets_no_deep_pass(overrides, skipped_part):
    queue = wr.plan_queue(_rebuilt_tokens(), _state(**overrides))
    assert queue.deep_passes == []
    assert any(skipped_part in reason for _what, reason in queue.skipped)


def test_details_changed_after_the_apply_are_noted_but_the_fills_and_deep_pass_still_go():
    # An import's persist can change a rebuilt work's details; the work still needs its tropes.
    queue = wr.plan_queue(_rebuilt_tokens(), _state(details={W_GALE: "something-else"}))
    assert len(queue.fills) == 2 and queue.deep_passes == [wr.DueDeepPass(W_GALE)]
    assert any("not the ones this report wrote" in note for note in queue.notes)


def test_an_edition_already_refilled_or_moved_gets_no_fill():
    editions = {E_EBOOK: wr.EditionNow(W_GALE, "ebook", False), E_AUDIO: wr.EditionNow(W_HARBOR, "audiobook", True)}
    queue = wr.plan_queue(_rebuilt_tokens(), _state(editions=editions))
    assert queue.fills == []
    assert [reason for _what, reason in queue.skipped] == [
        "already has an ISBN, page count or length again",
        "is on another work now",
    ]


def test_a_real_trope_is_one_the_shared_predicate_does_not_call_a_fallback():
    genres, moods = ("history",), ("informative",)
    assert wr.count_real_tropes(["History", "Informative", "The Long Retreat"], genres, moods) == 1


# --- the command line -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--apply", "--report", "r.json", "--works", "w.txt", "--expect-report-sha256", "a" * 64], "dry-run inputs"),
        (["--apply", "--report", "r.json"], "--expect-report-sha256"),
        (["--queue", "--report", "r.json"], "--expect-report-sha256"),
        (["--report", "r.json", "--checkpoint", "c.jsonl"], "--works"),
        (["--report", "r.json", "--works", "w.txt"], "--checkpoint"),
        (
            ["--report", "r.json", "--works", "w.txt", "--checkpoint", "c", "--expect-report-sha256", "a" * 64],
            "for --apply",
        ),
        (["--report", "r.json", "--works", "w.txt", "--checkpoint", "c", "--request-interval", "1.5"], "at least"),
        (["--queue", "--report", "r", "--expect-report-sha256", "a" * 64, "--interval-seconds", "5"], "at least"),
        (["--queue", "--report", "r", "--expect-report-sha256", "a" * 64, "--deep-delay-seconds", "60"], "at least"),
    ],
)
def test_the_command_line_refuses_arguments_that_do_not_belong_together(argv, message):
    with pytest.raises(RepairRefusedError, match=message):
        wr.check_arguments(wr.build_parser().parse_args(argv))


# --- the command line round trip, with the database read replaced -----------------------------------
#
# The real reads, the apply's locks and its writes run against Postgres in
# test/integration/test_work_rebuild_db.py (CI). These check the glue around them.


@pytest.fixture
def cli(monkeypatch):
    """The catalog the tool's reads return, a database label, and fake sources. `state.catalog`
    can be changed between runs; `state.applied` records what the apply was given."""
    harbor = work(work_id=W_HARBOR, title="A Harbor Nobody Charted", contributors=((A_VALE, "Corin Vale", "Author"),))
    state = SimpleNamespace(catalog=catalog(work(), harbor), label="db.example:5432/catalog", applied=[])
    sources = SimpleNamespace(hardcover=FakeHardcover({"Mara Ellison": hardcover_record()}))

    def read(db_manager, work_ids, *, archive=False, inputs=None):
        plan = wr.plan_rebuild(state.catalog, inputs) if inputs is not None else None
        return wr.Catalog({w: r for w, r in state.catalog.works.items() if w in work_ids}), plan

    @contextmanager
    def get_session():
        yield SimpleNamespace()

    def apply(session, report):
        state.applied.append(report)
        return wr.plan_rebuild(state.catalog, report.inputs), {"works_rebuilt": 1}

    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)
    monkeypatch.setattr(wr, "DatabaseManager", lambda: SimpleNamespace(engine=engine, get_session=get_session))
    monkeypatch.setattr(wr, "_read_catalog", read)
    monkeypatch.setattr(wr, "database_label", lambda engine: state.label)
    monkeypatch.setattr(wr, "apply_report", apply)
    monkeypatch.setattr(wr, "catalog_scouts", lambda: [sources.hardcover, FakeGoogle({}), FakeOpenLibrary({})])
    monkeypatch.setattr(wr, "time", SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic))
    state.sources = sources
    return state


def _cli_dry_run(tmp_path, name: str = "report.json") -> tuple[int, object]:
    works = tmp_path / "works.txt"
    works.write_text(f"{W_GALE}  # The Invented Gale\n{W_HARBOR}\n", encoding="utf-8")
    report = tmp_path / name
    code = wr.main(["--works", str(works), "--checkpoint", str(tmp_path / "answers.jsonl"), "--report", str(report)])
    return code, report


def test_the_dry_run_asks_each_work_once_writes_the_report_and_prints_its_sha256(cli, tmp_path, capsys):
    code, report = _cli_dry_run(tmp_path)
    out = capsys.readouterr().out
    assert code == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert {entry["work_id"]: entry["class"] for entry in payload["works"]} == {
        W_GALE: wr.REBUILD,
        W_HARBOR: wr.NOT_FOUND,
    }
    assert f"Report SHA-256: {report_store.sha256(report.read_bytes())}" in out
    assert cli.sources.hardcover.asked == [
        ("The Invented Gale", "Mara Ellison", wr.ASK_FORMAT),
        ("A Harbor Nobody Charted", "Corin Vale", wr.ASK_FORMAT),
    ]
    assert payload["summary"]["run"]["requests"][wr.HARDCOVER] == 3


def test_a_second_dry_run_with_the_same_checkpoint_asks_nothing(cli, tmp_path, capsys):
    _cli_dry_run(tmp_path)
    code, _report = _cli_dry_run(tmp_path, name="again.json")
    assert code == 0
    assert len(cli.sources.hardcover.asked) == 2
    assert "Asking about 0 works (2 answers kept" in capsys.readouterr().out


def test_a_report_is_never_overwritten(cli, tmp_path, capsys):
    _cli_dry_run(tmp_path)
    code, _report = _cli_dry_run(tmp_path)
    assert code == 1
    assert "REFUSED" in capsys.readouterr().out


def test_the_dry_run_refuses_a_work_id_that_is_not_in_the_catalog_before_asking(cli, tmp_path, capsys):
    cli.catalog = catalog(work())
    code, _report = _cli_dry_run(tmp_path)
    assert code == 1
    assert W_HARBOR in capsys.readouterr().out
    assert cli.sources.hardcover.asked == []


def test_the_apply_takes_the_pinned_report_and_refuses_one_made_against_another_database(cli, tmp_path, capsys):
    _code, report = _cli_dry_run(tmp_path)
    sha = report_store.sha256(report.read_bytes())
    cli.label = "other.example:5432/catalog"
    argv = ["--apply", "--report", str(report), "--expect-report-sha256", sha]
    assert wr.main(argv) == 1
    assert "--accept-report-database 'db.example:5432/catalog'" in capsys.readouterr().out
    assert cli.applied == []
    assert wr.main([*argv, "--accept-report-database", "db.example:5432/catalog"]) == 0
    assert len(cli.applied) == 1
    reviewed = json.loads(report.read_text(encoding="utf-8"))["operations"]
    assert cli.applied[0].operations == tuple(sorted(tuple(token) for token in reviewed))


def test_the_apply_refuses_a_report_whose_bytes_are_not_the_approved_ones(cli, tmp_path, capsys):
    _code, report = _cli_dry_run(tmp_path)
    assert wr.main(["--apply", "--report", str(report), "--expect-report-sha256", "0" * 64]) == 1
    assert "not the approved" in capsys.readouterr().out
    assert cli.applied == []


def test_the_dry_run_refuses_to_ask_when_hardcover_has_no_key(cli, tmp_path, capsys, monkeypatch):
    # Without a key the Hardcover scout answers nothing for every book, which would read as
    # "no record" and plan from the other two sources alone.
    keyless = FakeHardcover({"Mara Ellison": hardcover_record()})
    keyless.api_key = None
    monkeypatch.setattr(wr, "catalog_scouts", lambda: [keyless, FakeGoogle({}), FakeOpenLibrary({})])
    code, report = _cli_dry_run(tmp_path)
    assert code == 1
    assert "HARDCOVER_API_KEY" in capsys.readouterr().out
    assert keyless.asked == [] and not report.exists()


def test_after_a_work_with_a_failed_source_the_asking_waits_out_open_library_s_pause():
    works = {uid(800 + n): work(work_id=uid(800 + n)) for n in range(2)}
    scouts = [FakeHardcover({"Mara Ellison": hardcover_record()}), FakeGoogle({}), FakeOpenLibrary({}, fail=True)]
    clock = Clock()
    wr.ask_all(works, scouts, on_answer=lambda a: None, sleep=clock.sleep, clock=clock, progress=lambda line: None)
    # Once, between the two works: not after the last one.
    assert clock.slept.count(wr.FAILURE_PAUSE_SECONDS + 1) == 1


# --- review fixes (PR #328): a thin record, the same book, twins, format-less editions, the report ---


NOT_HC, NO_DESC, NO_GENRE = wr.THIN_NOT_HARDCOVER, wr.THIN_DESCRIPTION, wr.THIN_GENRE


@pytest.mark.parametrize(
    "sources, failed",
    [
        # Hardcover and Google Books have no record; Open Library alone gives a year.
        (
            {wr.OPEN_LIBRARY: google_record(genres=[], description="", original_publication_date="2004")},
            [NOT_HC, NO_DESC, NO_GENRE],
        ),
        # Google Books alone, with a description and one broad category.
        ({wr.GOOGLE_BOOKS: google_record(genres=["Fiction"])}, [NOT_HC, NO_DESC, NO_GENRE]),
        ({wr.HARDCOVER: hardcover_record(description="")}, [NO_DESC]),
        ({wr.HARDCOVER: hardcover_record(genres=[])}, [NO_GENRE]),
        # A placeholder for a description, and the one broad genre.
        (
            {wr.HARDCOVER: hardcover_record(description="No description available.", genres=["fiction"])},
            [NO_DESC, NO_GENRE],
        ),
        ({wr.HARDCOVER: hardcover_record(genres=["Fiction", "Nonfiction"])}, [NO_GENRE]),
        # Hardcover behind the credit but supplying nothing: the details would all be Google's.
        (
            {
                wr.HARDCOVER: hardcover_record(description="", genres=[], moods=[]),
                wr.GOOGLE_BOOKS: google_record(
                    description="A long enough description from Google Books, with plenty of words in it."
                ),
            },
            [NO_DESC],
        ),
    ],
)
def test_a_thin_fresh_record_is_left_alone_and_says_which_condition_failed(sources, failed):
    target = work()
    plan = plan_of(target, answer_for(target, {"Mara Ellison": sources}))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.THIN_RECORD
    assert entry["thin_because"] == failed
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.THIN_RECORD)]


def test_the_summary_lists_the_planned_works_that_lose_a_field(cli, tmp_path, capsys):
    record = hardcover_record(moods=[], original_publication_date=None)
    cli.sources.hardcover.answers = {"Mara Ellison": record}
    _cli_dry_run(tmp_path)
    out = capsys.readouterr().out
    assert "Planned works with a field cleared: 1" in out
    assert f"{W_GALE} 'The Invented Gale': year, moods" in out


def test_a_work_that_looks_like_the_same_book_is_still_planned_but_marked_and_listed():
    first = plan_of(work(), answer_for(work()))
    fresh = first.rebuilds[W_GALE]
    close = replace(fresh, description=f"{fresh.description} It was reissued in 2010.", genres=("history",))
    target = work(details=close)
    plan = plan_of(target, answer_for(target))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.REBUILD and entry["probably_same_book"] is True
    assert plan.report_only["probably_same_book"] == [{"work_id": W_GALE, "title": target.title}]
    assert wr.summarize(plan)["probably_same_book"] == 1


def test_another_book_is_not_marked_as_probably_the_same():
    plan = plan_of(work(), answer_for(work()))
    assert section(plan, W_GALE)["probably_same_book"] is False
    assert plan.report_only["probably_same_book"] == []


@pytest.mark.parametrize(
    "a, b, same",
    [
        ("A history of the winter storm of 1777.", "A history of the winter storm of 1777. Reissued with maps.", True),
        ("A history of the winter storm of 1777.", "A sweeping saga of a merchant prince in the Far East.", False),
        (None, "Anything at all.", False),
    ],
)
def test_the_description_overlap_test(a, b, same):
    assert wr.descriptions_overlap(a, b) is same


@pytest.mark.parametrize(
    "candidates, expected",
    [
        # Exactly the title, a contributor (any role) named exactly as an Author credit.
        ([(W_HARBOR, "The Invented Gale", "Mara Ellison")], [W_HARBOR]),
        ([(W_HARBOR, "The Invented Gale", "Corin Vale")], []),
        # The deep pass's lookup compares with `=`: another case is another title.
        ([(W_HARBOR, "the invented gale", "Mara Ellison")], []),
        ([(W_GALE, "The Invented Gale", "Mara Ellison")], []),
    ],
)
def test_a_twin_is_found_as_the_deep_pass_s_write_finds_a_work(candidates, expected):
    assert wr.twins_of(W_GALE, "The Invented Gale", ["Mara Ellison"], candidates) == expected


def test_a_work_with_a_twin_is_left_alone_in_its_own_class():
    target = work(twins=((W_HARBOR, "The Invented Gale"),))
    plan = plan_of(target, answer_for(target))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.TWIN
    assert entry["twins"] == [{"work_id": W_HARBOR, "title": "The Invented Gale"}]
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.TWIN)]


def test_a_work_named_in_detected_duplicates_is_left_alone_as_pending_a_merge():
    target = work(pending_merges=(W_HARBOR,))
    plan = plan_of(target, answer_for(target))
    assert section(plan, W_GALE)["class"] == wr.PENDING_MERGE
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.PENDING_MERGE)]


def test_an_edition_with_no_format_is_not_cleared_and_the_report_says_why():
    formatless = edition(E_NEW, None, isbn_13="9780000000009", page_count=10)
    target = work(editions=(edition(E_EBOOK, "ebook"), formatless))
    plan = plan_of(target, answer_for(target))
    assert [token[1] for token in ops(plan, wr.CLEAR_EDITION)] == [E_EBOOK]
    assert ops(plan, wr.KEEP_EDITION) == [(wr.KEEP_EDITION, E_NEW, W_GALE, formatless.fingerprint())]
    entry = section(plan, W_GALE)
    assert entry["editions_not_cleared"] == [
        {"edition_id": E_NEW, "reason": "it has no format, so the fill could never refill it"}
    ]
    assert entry["kept"]["editions"] == 2


def test_the_default_hardcover_pace_is_three_seconds_and_never_under_two():
    args = wr.build_parser().parse_args(["--report", "r", "--works", "w", "--checkpoint", "c"])
    assert args.request_interval == 3.0 and wr.MIN_REQUEST_INTERVAL == 2.0


def _reviewed(plan: wr.Plan) -> dict:
    return json.loads(_report(plan))


def test_a_display_only_edit_is_refused_although_it_is_not_hashed():
    target = work()
    plan = plan_of(target, answer_for(target))
    payload = _reviewed(plan)
    payload["works"][0]["details"]["description"]["new"] = "A gentler blurb the reviewer liked."
    report = wr.parse_report(json.dumps(payload))  # the hash covers only inputs and operations
    with pytest.raises(RepairRefusedError, match="what was reviewed") as refused:
        wr.check_reviewed(report, plan)
    message = str(refused.value)
    assert f"works[{W_GALE}].details.description.new" in message
    assert "a new dry run" in message and "no request" in message


def test_a_recorded_answer_edited_with_a_recomputed_hash_is_refused():
    target = work()
    plan = plan_of(target, answer_for(target))
    payload = _reviewed(plan)
    payload["inputs"]["answers"][0]["by_credit"][0]["sources"][wr.HARDCOVER]["record"]["description"] = (
        "A different history of a different storm, written by somebody else entirely."
    )
    inputs = wr.parse_report(json.dumps({**payload, "plan_sha256": "x"}), verify_hash=False).inputs
    edited = wr.plan_rebuild(catalog(target), inputs)
    payload["operations"] = [list(t) for t in edited.operations()]
    payload["plan_sha256"] = wr.plan_sha256(inputs, edited.operations())
    payload["summary"]["operations"] = len(edited.operations())
    report = wr.parse_report(json.dumps(payload))  # passes: the hash was recomputed
    with pytest.raises(RepairRefusedError, match="what was reviewed"):
        wr.check_reviewed(report, edited)


def test_an_unedited_report_matches_its_plan():
    target = work()
    plan = plan_of(target, answer_for(target))
    wr.check_reviewed(wr.parse_report(_report(plan)), plan)


# --- second review (PR #328): another edition, a stricter thin gate, refusal detail, twins at queue ---


def _illustrated(role: str) -> dict:
    return hardcover_record(
        contributors=[{"name": "Mara Ellison", "role": "Author"}, {"name": "Kit Inkwell", "role": role}]
    )


@pytest.mark.parametrize(
    "sources, reason_part",
    [
        ({wr.HARDCOVER: _illustrated("Illustrator")}, "Illustrator"),
        ({wr.HARDCOVER: _illustrated("Adapter")}, "Adapter"),
        ({wr.HARDCOVER: _illustrated("Artist")}, "Artist"),
        # A comics genre; cleaning would turn this one into plain "Fantasy", so the raw one is read.
        ({wr.HARDCOVER: hardcover_record(genres=["Comics & Graphic Novels / Fantasy", "history"])}, "comics"),
        ({wr.HARDCOVER: hardcover_record(genres=["manga", "history"])}, "comics"),
        # Hardcover and Open Library give first-publication years 14 years apart.
        (
            {
                wr.HARDCOVER: hardcover_record(),
                wr.OPEN_LIBRARY: google_record(published_date=None, original_publication_date="1990"),
            },
            "years",
        ),
    ],
)
def test_a_record_that_looks_like_another_edition_is_left_alone(sources, reason_part):
    target = work()
    plan = plan_of(target, answer_for(target, {"Mara Ellison": sources}))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.POSSIBLE_OTHER_EDITION
    assert any(reason_part in why for why in entry["other_edition_because"])
    assert plan.operations() == [(wr.LEAVE, W_GALE, wr.POSSIBLE_OTHER_EDITION)]
    assert wr.summarize(plan)["by_class"][wr.POSSIBLE_OTHER_EDITION] == 1


@pytest.mark.parametrize(
    "sources",
    [
        # A translator, an editor and a cover artist appear on the novel's own editions.
        {wr.HARDCOVER: _illustrated("Translator")},
        {wr.HARDCOVER: _illustrated("Editor")},
        {wr.HARDCOVER: _illustrated("Cover Artist")},
        # Google Books' date is the volume's (often a reprint): it is not compared.
        {wr.HARDCOVER: hardcover_record(), wr.GOOGLE_BOOKS: google_record(published_date="2015")},
        # Two years apart is within the margin.
        {
            wr.HARDCOVER: hardcover_record(),
            wr.OPEN_LIBRARY: google_record(published_date=None, original_publication_date="2002"),
        },
    ],
)
def test_the_novel_s_own_editions_are_not_taken_for_another_edition(sources):
    target = work()
    assert section(plan_of(target, answer_for(target, {"Mara Ellison": sources})), W_GALE)["class"] == wr.REBUILD


def test_a_role_the_stored_work_already_has_is_not_a_sign_of_another_edition():
    target = work(contributors=((A_ELLISON, "Mara Ellison", "Author"), (A_DRAWER, "Kit Inkwell", "Illustrator")))
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: _illustrated("Illustrator")}}))
    assert section(plan, W_GALE)["class"] == wr.REBUILD


def test_the_operator_can_state_that_the_work_is_the_other_edition():
    ids, accepted = wr.parse_works_file(f"{W_GALE} accept-other-edition  # the graphic novel\n{W_HARBOR}\n")
    assert ids == (W_GALE, W_HARBOR) and accepted == (W_GALE,)
    target = work()
    answer = answer_for(target, {"Mara Ellison": {wr.HARDCOVER: _illustrated("Illustrator")}})
    plan = wr.plan_rebuild(
        catalog(target), wr.PlanInputs(work_ids=(W_GALE,), answers=(answer,), accept_other_edition=(W_GALE,))
    )
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.REBUILD and entry["accepted_as_other_edition"] is True
    assert plan.inputs.to_json()["accept_other_edition"] == [W_GALE]


def test_a_flag_other_than_the_override_is_refused():
    with pytest.raises(PlanError, match="accept-other-edition"):
        wr.parse_works_file(f"{W_GALE} accept-other\n")


@pytest.mark.parametrize(
    "text, real",
    [
        ("A history of the winter storm of 1777 and the army that weathered it.", True),
        ("No description available.", False),
        ("Description coming soon for this title, please check back later.", False),
        ("Short.", False),
        (None, False),
    ],
)
def test_what_counts_as_a_real_description(text, real):
    assert wr.real_description(text) is real


def test_a_refusal_names_the_work_and_field_that_differ_and_counts_the_rest():
    target = work()
    plan = plan_of(target, answer_for(target))
    payload = _reviewed(plan)
    payload["works"][0]["kept"]["suggestions"] = 7
    payload["works"][0]["kept"]["to_read"] = 7
    with pytest.raises(RepairRefusedError) as refused:
        wr.check_reviewed(wr.parse_report(json.dumps(payload)), plan)
    message = str(refused.value)
    assert f"works[{W_GALE}].kept.suggestions" in message and f"works[{W_GALE}].kept.to_read" in message


def test_the_queue_skips_the_deep_pass_of_a_work_that_has_a_twin_now():
    queue = wr.plan_queue(_rebuilt_tokens(), _state(twins={W_GALE: (W_HARBOR,)}))
    assert queue.deep_passes == []
    assert any("twin" in reason for _what, reason in queue.skipped)


def test_the_queue_skips_the_deep_pass_of_a_work_waiting_for_a_merge_now():
    queue = wr.plan_queue(_rebuilt_tokens(), _state(pending_merges={W_GALE: (W_HARBOR,)}))
    assert queue.deep_passes == []
    assert any("detected_duplicates" in reason for _what, reason in queue.skipped)


def test_the_queue_skips_a_rebuilt_work_that_no_longer_exists():
    queue = wr.plan_queue(_rebuilt_tokens(), _state(details={}, editions={}))
    assert queue.fills == [] and queue.deep_passes == []
    assert (f"work {W_GALE}", "no longer exists") in queue.skipped


# --- the comics trigger does not trust the stored genres (they are the other book's) -----------------

COMICS_STORED = replace(WRONG, genres=("Comics Graphic Novels", "Comics", "Fantasy"), year=2010)


def test_a_comics_genre_on_the_fresh_record_fires_even_when_the_stored_work_has_one():
    # The stored details came from the adaptation, so they cannot vouch for the record.
    target = work(details=COMICS_STORED)
    record = hardcover_record(genres=["Comics & Graphic Novels / Fantasy", "fantasy"])
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: record}}))
    entry = section(plan, W_GALE)
    assert entry["class"] == wr.POSSIBLE_OTHER_EDITION
    assert any("comics genre" in why and "accept-other-edition" in why for why in entry["other_edition_because"])


def test_a_work_that_really_is_the_comic_is_rebuilt_with_the_override():
    target = work(details=COMICS_STORED)
    record = hardcover_record(genres=["Comics & Graphic Novels / Fantasy", "fantasy"])
    answer = answer_for(target, {"Mara Ellison": {wr.HARDCOVER: record}})
    plan = wr.plan_rebuild(
        catalog(target), wr.PlanInputs(work_ids=(W_GALE,), answers=(answer,), accept_other_edition=(W_GALE,))
    )
    assert section(plan, W_GALE)["class"] == wr.REBUILD


def test_a_novel_matched_to_its_illustrated_adaptation_fires_all_three_triggers():
    # The shape of a live case: Hardcover returns the adaptation (an illustrator, a 2010s
    # year, comics genres), Open Library the 1990 novel.
    target = work(details=COMICS_STORED)
    adaptation = hardcover_record(
        contributors=[{"name": "Mara Ellison", "role": "Author"}, {"name": "Kit Inkwell", "role": "Illustrator"}],
        genres=["Comics Graphic Novels", "fantasy"],
        original_publication_date="2011-02-01",
    )
    novel = google_record(published_date=None, original_publication_date="1990", genres=[])
    plan = plan_of(target, answer_for(target, {"Mara Ellison": {wr.HARDCOVER: adaptation, wr.OPEN_LIBRARY: novel}}))
    reasons = section(plan, W_GALE)["other_edition_because"]
    assert section(plan, W_GALE)["class"] == wr.POSSIBLE_OTHER_EDITION
    assert len(reasons) == 3
    assert (
        "Illustrator" in reasons[0] and "comics genre" in reasons[1] and "2011" in reasons[2] and "1990" in reasons[2]
    )


def test_the_hardcover_worst_case_is_the_scouts_own_chain():
    """The series backfill pins the same chain to the real scout (two searches since GH #230,
    the book request and its two retries for an ebook); both tools ask the same way."""
    from agentic_librarian.etl import series_backfill

    assert wr.WORST_HARDCOVER_REQUESTS_PER_CREDIT == series_backfill.WORST_REQUESTS_PER_CREDIT == 5


def test_an_answer_from_an_older_hardcover_lookup_loads_and_is_asked_again(tmp_path):
    """GH #230, review of PR #331: the rehearsal's checkpoint holds answers the scout gave
    before the same-title fix. They load (the report shows them) but are not reused."""
    from agentic_librarian.scouts.metadata_scout import HARDCOVER_LOOKUP_VERSION

    path = tmp_path / "answers.jsonl"
    target = work()
    wr.Checkpoint.open(str(path), "db-a")  # writes the header
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"work_id": W_GALE, "answer": answer_for(target).to_json()}) + "\n")

    again = wr.Checkpoint.open(str(path), "db-a")

    assert again.reusable(target) is None
    assert again.older_lookup(target)
    assert again.latest(W_GALE) is None  # not planned from until asked again
    again.add(answer_for(target))
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["hardcover_lookup_version"] == (
        HARDCOVER_LOOKUP_VERSION
    )
    fresh = wr.Checkpoint.open(str(path), "db-a")
    assert fresh.reusable(target) == answer_for(target)
    assert not fresh.older_lookup(target)


def test_a_hardcover_record_whose_lookup_did_not_finish_is_a_failure_not_an_answer():
    """PR #331 review (Codex): when Hardcover's second search gets no answer the scout keeps
    page 1's pick, marked `lookup_incomplete`. Kept as an answer, a transient failure would
    store the comic adaptation for good; it is a failed source, asked again next run."""
    record = {**hardcover_record(), "lookup_incomplete": True}
    scouts = [FakeHardcover({"Mara Ellison": record}), FakeGoogle({}), FakeOpenLibrary({})]

    [answer], _outcome = _ask(work(), scouts)

    assert answer.failed
    assert answer.by_credit[0].sources[wr.HARDCOVER].status == wr.FAILED
    assert "did not finish" in answer.by_credit[0].sources[wr.HARDCOVER].detail


def test_an_answer_from_an_older_lookup_is_not_in_the_report_when_it_was_not_asked_again(tmp_path):
    """PR #331 review (Codex): a run that stops early (budget, failures) must not plan from
    the answers it did not get to ask again."""
    path = tmp_path / "answers.jsonl"
    target = work()
    wr.Checkpoint.open(str(path), "db-a")
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"work_id": W_GALE, "answer": answer_for(target).to_json()}) + "\n")

    assert wr.Checkpoint.open(str(path), "db-a").latest(W_GALE) is None
