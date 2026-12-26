"""GH #193 / #236 narrator repair: planning, the report and the Hardcover pass, without a database.

The plan is a pure function of the catalog, Hardcover's recorded answers and the owner's
inputs; the apply re-plans from the same inputs, so these tests pin what each case plans."""

from __future__ import annotations

import json

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import narrator_repair as nr
from agentic_librarian.etl.merge_repair import PlanError, ReportError
from agentic_librarian.etl.narrator_repair import Answer, AudioEdition, Catalog, PlanInputs, plan_repair
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.style_vocab.service import StyleHolding


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


E1, E2, E3, E4 = (uid(900 + i) for i in range(4))
EBOOK = uid(950)
KOBNA, KOBNA_PLAIN, JANE, BRIGGS, BRIGGS_TYPO, JARVIS, GUESS = (uid(i) for i in range(1, 8))
TITLES = {E1: "Whispers Under Ground", E2: "Foxglove Summer", E3: "Moon Over Soho", E4: "Good Omens"}
AUTHORS = {E1: "Ben Aaronovitch", E2: "Ben Aaronovitch", E3: "Ben Aaronovitch", E4: "Neil Gaiman"}


def edition(edition_id: str, *, isbn: str = "", minutes: int | None = None) -> AudioEdition:
    return AudioEdition(
        work_id=uid(800 + int(edition_id[-3:])),
        title=TITLES[edition_id],
        author=AUTHORS[edition_id],
        isbn=isbn,
        audio_minutes=minutes,
    )


def catalog(narrators: dict[str, str], links: set[tuple[str, str]], editions=None, **extra) -> Catalog:
    eds = editions if editions is not None else {e: edition(e) for e in (E1, E2, E3, E4)}
    return Catalog(narrators=narrators, links=frozenset(links), editions=eds, **extra)


def answer(
    edition_id: str,
    names=(),
    *,
    minutes: int | None = None,
    status: str = nr.FOUND,
    isbn: str = "",
    selected_isbn: str | None = None,
    narrators_from: str | None = None,
    production: bool = False,
    unlabelled: bool = False,
    **asked,
) -> Answer:
    """Hardcover's answer; by default the narrators are the selected edition's own credits and,
    when an ISBN was asked, that edition is the one with it."""
    return Answer(
        edition_id=edition_id,
        title=asked.get("title", TITLES[edition_id]),
        author=asked.get("author", AUTHORS[edition_id]),
        isbn=isbn,
        status=status,
        narrators=tuple(names),
        audio_minutes=minutes,
        selected_isbn=isbn if selected_isbn is None else selected_isbn,
        narrators_from=(md_scout.SELECTED_EDITION if names else "") if narrators_from is None else narrators_from,
        selected_is_production=production,
        selected_is_unlabelled=unlabelled,
    )


def ops(plan, name: str) -> list[tuple]:
    return sorted(token for token in plan.operations() if token[0] == name)


def approval(plan, edition_id: str) -> tuple[str, str, str]:
    """The owner's path: copy the listed approve_line for that edition."""
    [line] = [
        d["approve_line"] for d in plan.report_only["disagreements_not_approved"] if d["edition_id"] == edition_id
    ]
    return nr.parse_approve_file(line)[0]


# --- backfill ---------------------------------------------------------------------------------------


def test_an_edition_with_no_narrators_takes_hardcovers_reusing_a_spelling_variant_row():
    cat = catalog({KOBNA_PLAIN: "Kobna Holdbrook Smith"}, set())
    plan = plan_repair(cat, PlanInputs(answers=(answer(E1, ["Kobna Holdbrook-Smith", "Sophie Aldred"]),)))

    key = "sophie aldred"
    assert plan.operations() == sorted(
        [
            (nr.CREATE_NARRATOR, key, "Sophie Aldred"),
            (nr.ADD_NARRATOR, E1, KOBNA_PLAIN, nr.FILL),
            (nr.ADD_NARRATOR, E1, nr.NEW + key, nr.FILL),
        ]
    )
    [fill] = plan.sections["fills"]
    assert fill["hardcover"] == ["Kobna Holdbrook-Smith", "Sophie Aldred"]
    assert plan.sections["narrators_created"] == [{"key": key, "name": "Sophie Aldred"}]


def test_a_hardcover_name_in_another_word_order_is_a_new_narrator_not_the_stored_one():
    # Persist's rule: only the same words in order resolve to a row ("Lee James" is not "James Lee").
    cat = catalog({JANE: "James Lee"}, set())
    plan = plan_repair(cat, PlanInputs(answers=(answer(E1, ["Lee James"]),)))
    assert ops(plan, nr.ADD_NARRATOR) == [(nr.ADD_NARRATOR, E1, nr.NEW + "lee james", nr.FILL)]


def test_one_new_person_spelled_two_ways_on_two_editions_is_created_once():
    plan = plan_repair(
        catalog({}, set()),
        PlanInputs(answers=(answer(E1, ["Kobna Holdbrook-Smith"]), answer(E2, ["Kobna Holdbrook Smith"]))),
    )
    assert ops(plan, nr.CREATE_NARRATOR) == [(nr.CREATE_NARRATOR, "kobna holdbrook smith", "Kobna Holdbrook-Smith")]
    assert {token[1] for token in ops(plan, nr.ADD_NARRATOR)} == {E1, E2}


@pytest.mark.parametrize(
    ("stored_isbn", "hardcover", "verified"),
    [
        ("", {}, True),  # no ISBN to check, the selection is a reading, its own credits
        ("9781481525497", {"selected_isbn": "9781481525497"}, True),  # Hardcover selected this very edition
        ("9781481525497", {"selected_isbn": "9781910281918"}, False),  # another edition's credits
        ("", {"production": True}, False),  # a dramatisation's cast is not a reading's narrator
        ("", {"narrators_from": md_scout.OTHER_EDITION}, False),  # borrowed from another recording
        ("", {"narrators_from": md_scout.BOOK_CREDIT}, False),  # a book-level credit
        # GH #304: an edition Hardcover gives no language was taken on its title, ISBN group and
        # country. That is not verified, even when it carries the stored ISBN.
        ("", {"unlabelled": True}, False),
        ("9781481525497", {"selected_isbn": "9781481525497", "unlabelled": True}, False),
    ],
    ids=[
        "no_isbn_reading",
        "same_isbn",
        "other_isbn",
        "production",
        "other_edition",
        "book_credit",
        "unlabelled_reading",
        "unlabelled_same_isbn",
    ],
)
def test_a_fill_is_automatic_only_when_the_narrators_are_this_editions_own(stored_isbn, hardcover, verified):
    cat = catalog({}, set(), editions={E4: edition(E4, isbn=stored_isbn)})
    reply = answer(E4, ["Martin Jarvis"], isbn=stored_isbn, **hardcover)

    plan = plan_repair(cat, PlanInputs(answers=(reply,)))

    if verified:
        assert ops(plan, nr.ADD_NARRATOR) == [(nr.ADD_NARRATOR, E4, nr.NEW + "martin jarvis", nr.FILL)]
        return
    assert plan.operations() == []
    [listed] = plan.report_only["disagreements_not_approved"]
    assert listed["class"] == nr.FILL_UNVERIFIED
    # The owner sees why: everything the scout said about the edition it selected.
    assert listed["hardcover_provenance"] == {
        "narrators_from": reply.narrators_from,
        "selected_isbn": reply.selected_isbn,
        "stored_isbn": stored_isbn,
        "selected_is_production": reply.selected_is_production,
        "selected_is_unlabelled": reply.selected_is_unlabelled,
    }
    approved = plan_repair(cat, PlanInputs(answers=(reply,), approve=(approval(plan, E4),)))
    assert ops(approved, nr.ADD_NARRATOR) == [(nr.ADD_NARRATOR, E4, nr.NEW + "martin jarvis", nr.FILL_UNVERIFIED)]


def test_a_replace_waits_for_the_owners_approval():
    # The model's guess is stored; Hardcover credits someone else entirely.
    cat = catalog({GUESS: "Joe Eyre", JARVIS: "Martin Jarvis"}, {(E4, GUESS)})
    answers = (answer(E4, ["Martin Jarvis"]),)

    plan = plan_repair(cat, PlanInputs(answers=answers))

    assert plan.operations() == []
    [listed] = plan.report_only["disagreements_not_approved"]
    assert listed["class"] == nr.REPLACE
    digest = nr.approval_digest(nr.REPLACE, [GUESS], ["Martin Jarvis"])
    assert listed["approve_line"] == f"{E4} replace {digest}"
    assert listed["stored"] == [{"narrator_id": GUESS, "name": "Joe Eyre"}]
    assert listed["hardcover"] == ["Martin Jarvis"]


def test_an_approved_replace_swaps_the_narrators_and_retires_the_one_left_on_nothing():
    cat = catalog({GUESS: "Joe Eyre", JARVIS: "Martin Jarvis"}, {(E4, GUESS)})
    answers = (answer(E4, ["Martin Jarvis"]),)
    first = plan_repair(cat, PlanInputs(answers=answers))

    plan = plan_repair(cat, PlanInputs(answers=answers, approve=(approval(first, E4),)))

    assert plan.operations() == sorted(
        [
            (nr.REMOVE_NARRATOR, E4, GUESS, nr.REPLACE),
            (nr.ADD_NARRATOR, E4, JARVIS, nr.REPLACE),
            (nr.RETIRE_ORPHAN, GUESS),
        ]
    )
    assert [o["narrator_id"] for o in plan.sections["orphans_retired"]] == [GUESS]


@pytest.mark.parametrize(
    ("change_after_review", "what"),
    [
        ({"answers": (answer(E4, ["Michael Sheen"]),)}, "Hardcover names someone else"),
        ({"links": {(E4, GUESS), (E4, JANE)}}, "a narrator was stored since"),
        ({"links": {(E4, JANE)}}, "a different narrator is stored"),
    ],
    ids=["hardcover_changed", "stored_grew", "stored_changed"],
)
def test_an_approval_binds_exactly_what_was_reviewed(change_after_review, what):
    narrators = {GUESS: "Joe Eyre", JARVIS: "Martin Jarvis", JANE: "Jane Doe"}
    answers = (answer(E4, ["Martin Jarvis"]),)
    reviewed = plan_repair(catalog(narrators, {(E4, GUESS)}), PlanInputs(answers=answers))
    approved = approval(reviewed, E4)

    cat = catalog(narrators, change_after_review.get("links", {(E4, GUESS)}))
    with pytest.raises(PlanError, match=f"approval {E4} replace"):
        plan_repair(cat, PlanInputs(answers=change_after_review.get("answers", answers), approve=(approved,)))


@pytest.mark.parametrize(
    ("extra_links", "holdings", "reason"),
    [
        ({(E1, GUESS)}, {}, None),  # still on another edition: not unlinked at all
        ({(EBOOK, GUESS)}, {}, None),  # a link on any format counts
        (set(), {GUESS: StyleHolding(links=3, record_outcome="tagged")}, "holds style rows"),
        (set(), {GUESS: StyleHolding(record_outcome="not_enough_evidence")}, "holds style rows"),
    ],
)
def test_a_replaced_narrator_with_other_links_or_style_rows_is_kept(extra_links, holdings, reason):
    cat = catalog({GUESS: "Joe Eyre", JARVIS: "Martin Jarvis"}, {(E4, GUESS)} | extra_links, holdings=holdings)
    answers = (answer(E4, ["Martin Jarvis"]),)
    first = plan_repair(cat, PlanInputs(answers=answers))

    plan = plan_repair(cat, PlanInputs(answers=answers, approve=(approval(first, E4),)))

    assert ops(plan, nr.REMOVE_NARRATOR) == [(nr.REMOVE_NARRATOR, E4, GUESS, nr.REPLACE)]
    assert ops(plan, nr.RETIRE_ORPHAN) == []
    kept = plan.report_only["unlinked_narrators_kept"]
    assert [k.get("reason") for k in kept] == ([reason] if reason else [])


def test_an_add_waits_for_approval_then_adds_only_the_missing_name():
    cat = catalog({KOBNA: "Kobna Holdbrook-Smith"}, {(E1, KOBNA)})
    answers = (answer(E1, ["Kobna Holdbrook Smith", "Sophie Aldred"]),)

    waiting = plan_repair(cat, PlanInputs(answers=answers))
    assert waiting.operations() == []
    assert [d["class"] for d in waiting.report_only["disagreements_not_approved"]] == [nr.ADD]

    plan = plan_repair(cat, PlanInputs(answers=answers, approve=(approval(waiting, E1),)))
    assert ops(plan, nr.ADD_NARRATOR) == [(nr.ADD_NARRATOR, E1, nr.NEW + "sophie aldred", nr.ADD)]
    assert ops(plan, nr.REMOVE_NARRATOR) == []


def test_agreement_plans_nothing_and_a_stored_extra_name_is_only_reported():
    cat = catalog({KOBNA: "Kobna Holdbrook-Smith", JANE: "Jane Doe"}, {(E1, KOBNA), (E2, KOBNA), (E2, JANE)})

    plan = plan_repair(
        cat, PlanInputs(answers=(answer(E1, ["Kobna Holdbrook Smith"]), answer(E2, ["Kobna Holdbrook-Smith"])))
    )

    assert plan.operations() == []
    assert [d["edition_id"] for d in plan.report_only["stored_names_hardcover_lacks"]] == [E2]


@pytest.mark.parametrize(("stored", "planned"), [(None, True), (500, False)])
def test_length_is_filled_only_when_unknown(stored, planned):
    cat = catalog({}, set(), editions={E1: edition(E1, minutes=stored)})

    plan = plan_repair(cat, PlanInputs(answers=(answer(E1, [], minutes=612),)))

    assert ops(plan, nr.SET_AUDIO_MINUTES) == ([(nr.SET_AUDIO_MINUTES, E1, "612")] if planned else [])


@pytest.mark.parametrize("status", [nr.NO_RECORD, nr.REFUSED, nr.FAILED, nr.NO_AUTHOR])
def test_an_edition_hardcover_could_not_answer_is_never_touched(status):
    cat = catalog({GUESS: "Joe Eyre"}, {(E4, GUESS)}, editions={E4: edition(E4)})

    plan = plan_repair(cat, PlanInputs(answers=(answer(E4, ["Martin Jarvis"], minutes=752, status=status),)))

    assert plan.operations() == []
    assert [e["edition_id"] for e in plan.report_only[f"hardcover_{status}"]] == [E4]


def test_a_record_with_no_narrators_still_fills_the_length_but_no_narrator():
    cat = catalog({}, set(), editions={E1: edition(E1)})
    plan = plan_repair(cat, PlanInputs(answers=(answer(E1, [], minutes=612),)))
    assert plan.operations() == [(nr.SET_AUDIO_MINUTES, E1, "612")]
    assert [e["edition_id"] for e in plan.report_only["hardcover_no_narrators"]] == [E1]


def test_an_answer_to_a_question_no_longer_asked_is_stale():
    # The work was renamed (or got another ISBN) after Hardcover was asked.
    cat = catalog({}, set(), editions={E1: edition(E1, isbn="9781780628493")})

    plan = plan_repair(cat, PlanInputs(answers=(answer(E1, ["Kobna Holdbrook-Smith"]),)))

    assert plan.operations() == []
    assert [e["edition_id"] for e in plan.report_only["stale_answers"]] == [E1]


@pytest.mark.parametrize(
    ("approve", "message"),
    [
        ((E4, nr.ADD, "000000000000"), "now give replace"),  # Hardcover's answer gives replace
        ((E1, nr.REPLACE, "000000000000"), "now give fill"),  # a verified fill needs no approval
        ((E2, nr.ADD, "000000000000"), "not asked"),
        ((uid(999), nr.REPLACE, "000000000000"), "no such audiobook edition"),
        ((E4, "fill", "000000000000"), "must be one of"),
    ],
)
def test_an_approval_that_does_not_match_the_plan_refuses(approve, message):
    cat = catalog({GUESS: "Joe Eyre"}, {(E4, GUESS)})
    answers = (answer(E4, ["Martin Jarvis"]), answer(E1, ["Kobna Holdbrook-Smith"]))
    with pytest.raises(PlanError, match=message):
        plan_repair(cat, PlanInputs(answers=answers, approve=(approve,)))


def test_the_class_is_part_of_the_token():
    # A fill that became an add between review and apply must read as drift.
    cat_empty = catalog({KOBNA: "Kobna Holdbrook-Smith"}, set())
    cat_one = catalog({KOBNA: "Kobna Holdbrook-Smith", JANE: "Jane Doe"}, {(E1, JANE)})
    answers = (answer(E1, ["Jane Doe", "Kobna Holdbrook-Smith"]),)
    fill = plan_repair(cat_empty, PlanInputs(answers=answers))
    first = plan_repair(cat_one, PlanInputs(answers=answers))
    add = plan_repair(cat_one, PlanInputs(answers=answers, approve=(approval(first, E1),)))
    assert (nr.ADD_NARRATOR, E1, KOBNA, nr.FILL) in fill.operations()
    assert (nr.ADD_NARRATOR, E1, KOBNA, nr.ADD) in add.operations()


# --- merges -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "basis"),
    [
        ("Kobna Holdbrook-Smith", "Kobna Holdbrook Smith", nr.PUNCTUATION),
        ("José García", "Jose Garcia", nr.PUNCTUATION),
        ("Lee James", "James Lee", nr.WORD_ORDER),
        ("Smith, Jane", "Jane Smith", nr.WORD_ORDER),
        ("R. R. Smith", "R. Smith", nr.SET_COLLAPSE),
        ("Dan Dan", "Dan", nr.SET_COLLAPSE),
        ("Edward W. Robertson", "Edward Robertson", "initials"),
        ("Stephen Briggs", "Stephan Briggs", "spelling"),
        ("Jane Holdbrook-Smith", "Kobna Holdbrook-Smith", None),
        ("Stephen Fry", "Stephen Briggs", None),
    ],
)
def test_merge_basis(a, b, basis):
    assert nr.merge_basis(a, b) == basis
    assert nr.merge_basis(b, a) == basis


def test_same_words_in_order_merge_into_the_row_on_more_editions_catalog_wide():
    cat = catalog(
        {KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith", JANE: "Jane Holdbrook-Smith"},
        {(E1, KOBNA), (E2, KOBNA), (E4, KOBNA), (E3, KOBNA_PLAIN), (E2, KOBNA_PLAIN), (E3, JANE)},
    )

    plan = plan_repair(cat, PlanInputs())

    assert plan.operations() == sorted(
        [
            (nr.DROP_LINK, E2, KOBNA_PLAIN, KOBNA),  # the survivor is on that edition already
            (nr.REPOINT_LINK, E3, KOBNA_PLAIN, KOBNA),
            (nr.MERGE_NARRATOR, KOBNA_PLAIN, KOBNA),
        ]
    )
    [group] = plan.sections["merges"]
    assert group["survivor"]["narrator_id"] == KOBNA
    assert [(m["narrator_id"], m["basis"], m["class"]) for m in group["merged"]] == [
        (KOBNA_PLAIN, nr.PUNCTUATION, nr.PUNCTUATION)
    ]


@pytest.mark.parametrize(
    ("survivor_name", "loser_name", "klass"),
    [
        ("James Lee", "Lee James", nr.WORD_ORDER),
        ("R. R. Smith", "R. Smith", nr.SET_COLLAPSE),
        ("Stephen Briggs", "Stephan Briggs", nr.NEAR_DUPLICATE),
        ("Edward W. Robertson", "Edward Robertson", nr.NEAR_DUPLICATE),
    ],
)
def test_looser_bases_merge_only_on_a_shared_audiobook_edition(survivor_name, loser_name, klass):
    names = {BRIGGS: survivor_name, BRIGGS_TYPO: loser_name}
    apart = plan_repair(catalog(names, {(E1, BRIGGS), (E2, BRIGGS), (E3, BRIGGS_TYPO)}), PlanInputs())
    assert apart.operations() == []

    # A shared edition of another format does not count.
    ebook = plan_repair(
        catalog(names, {(E1, BRIGGS), (E2, BRIGGS), (EBOOK, BRIGGS), (EBOOK, BRIGGS_TYPO)}), PlanInputs()
    )
    assert ebook.operations() == []

    shared = plan_repair(catalog(names, {(E1, BRIGGS), (E2, BRIGGS), (E2, BRIGGS_TYPO)}), PlanInputs())
    assert ops(shared, nr.MERGE_NARRATOR) == [(nr.MERGE_NARRATOR, BRIGGS_TYPO, BRIGGS)]
    assert shared.sections["merges"][0]["merged"][0]["class"] == klass


def test_a_tied_spelling_pair_waits_for_the_operator():
    names = {BRIGGS: "Stephen Briggs", BRIGGS_TYPO: "Stephan Briggs"}
    cat = catalog(names, {(E2, BRIGGS), (E2, BRIGGS_TYPO)})

    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    assert len(plan.report_only["merge_needs_decision"]) == 1

    chosen = plan_repair(cat, PlanInputs(survivors=(BRIGGS,)))
    assert ops(chosen, nr.MERGE_NARRATOR) == [(nr.MERGE_NARRATOR, BRIGGS_TYPO, BRIGGS)]


def test_an_all_caps_survivor_takes_the_well_formed_name():
    cat = catalog({KOBNA: "KOBNA HOLDBROOK-SMITH", KOBNA_PLAIN: "Kobna Holdbrook Smith"}, {(E1, KOBNA), (E2, KOBNA)})
    plan = plan_repair(cat, PlanInputs())
    assert ops(plan, nr.RENAME_NARRATOR) == [
        (nr.RENAME_NARRATOR, KOBNA, "KOBNA HOLDBROOK-SMITH", "Kobna Holdbrook Smith")
    ]


def test_a_merged_rows_style_tags_move_to_a_survivor_that_has_none():
    cat = catalog(
        {KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith"},
        {(E1, KOBNA), (E2, KOBNA), (E3, KOBNA_PLAIN)},
        holdings={KOBNA_PLAIN: StyleHolding(links=4, record_outcome="tagged")},
        style_fingerprints={KOBNA_PLAIN: "abc123"},
    )

    plan = plan_repair(cat, PlanInputs())

    assert ops(plan, nr.MOVE_STYLE_TAGS) == [(nr.MOVE_STYLE_TAGS, KOBNA_PLAIN, KOBNA)]
    assert ops(plan, nr.STYLE_ROWS) == [(nr.STYLE_ROWS, KOBNA_PLAIN, "4", "tagged", "0", "abc123")]
    assert plan.archive_scope() == {"scouted_style_tags": [], "scout_records": []}


def test_a_merged_rows_style_tags_are_dropped_and_archived_when_the_survivor_has_its_own():
    cat = catalog(
        {KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith"},
        {(E1, KOBNA), (E2, KOBNA), (E3, KOBNA_PLAIN)},
        holdings={
            KOBNA: StyleHolding(links=2, record_outcome="tagged"),
            KOBNA_PLAIN: StyleHolding(links=4, record_outcome="tagged"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    assert ops(plan, nr.DROP_STYLE_TAGS) == [(nr.DROP_STYLE_TAGS, KOBNA_PLAIN, KOBNA)]
    assert plan.archive_scope() == {"scouted_style_tags": [KOBNA_PLAIN], "scout_records": [KOBNA_PLAIN]}


def test_a_hardcover_name_spelled_like_a_merged_row_goes_to_its_survivor():
    names = {BRIGGS: "Stephen Briggs", BRIGGS_TYPO: "Stephan Briggs"}
    cat = catalog(names, {(E1, BRIGGS), (E2, BRIGGS), (E2, BRIGGS_TYPO)})

    plan = plan_repair(cat, PlanInputs(answers=(answer(E3, ["Stephan Briggs"]),)))

    assert ops(plan, nr.ADD_NARRATOR) == [(nr.ADD_NARRATOR, E3, BRIGGS, nr.FILL)]
    assert ops(plan, nr.CREATE_NARRATOR) == []


# --- excluded narrators -----------------------------------------------------------------------------


def test_an_excluded_narrator_is_never_merged():
    cat = catalog({KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith"}, {(E1, KOBNA)})
    assert plan_repair(cat, PlanInputs(exclude_narrators=(KOBNA_PLAIN,))).operations() == []
    assert plan_repair(cat, PlanInputs(exclude_narrators=(KOBNA,))).operations() == []


def test_an_excluded_narrator_is_never_removed_by_a_replace_nor_retired():
    cat = catalog({GUESS: "Joe Eyre", JARVIS: "Martin Jarvis"}, {(E4, GUESS)})
    answers = (answer(E4, ["Martin Jarvis"]),)
    approved = approval(plan_repair(cat, PlanInputs(answers=answers)), E4)

    plan = plan_repair(cat, PlanInputs(answers=answers, exclude_narrators=(GUESS,)))
    assert plan.operations() == []
    [left] = plan.report_only["excluded_narrators_left_alone"]
    assert left["excluded"] == [GUESS]
    with pytest.raises(PlanError, match="excluded narrator"):
        plan_repair(cat, PlanInputs(answers=answers, approve=(approved,), exclude_narrators=(GUESS,)))


def test_an_excluded_narrator_is_never_the_target_of_a_hardcover_name():
    cat = catalog({JARVIS: "Martin Jarvis"}, set())

    plan = plan_repair(cat, PlanInputs(answers=(answer(E4, ["Martin Jarvis"]),), exclude_narrators=(JARVIS,)))

    assert plan.operations() == []  # nor a second "Martin Jarvis" row (it would break uq_narrators_name_lower)
    assert [e["edition_id"] for e in plan.report_only["excluded_narrators_left_alone"]] == [E4]


def test_an_excluded_narrator_is_never_relinked_by_a_merge_of_others():
    names = {KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith", JANE: "KOBNA  HOLDBROOK SMITH"}
    cat = catalog(names, {(E1, KOBNA), (E2, KOBNA), (E3, KOBNA_PLAIN), (E3, JANE)})

    plan = plan_repair(cat, PlanInputs(exclude_narrators=(JANE,)))

    assert ops(plan, nr.MERGE_NARRATOR) == [(nr.MERGE_NARRATOR, KOBNA_PLAIN, KOBNA)]
    assert all(JANE not in token for token in plan.operations())


# --- the report -------------------------------------------------------------------------------------


def _sample_plan():
    cat = catalog(
        {KOBNA: "Kobna Holdbrook-Smith", KOBNA_PLAIN: "Kobna Holdbrook Smith", GUESS: "Joe Eyre"},
        {(E1, KOBNA), (E2, KOBNA), (E3, KOBNA_PLAIN), (E4, GUESS)},
    )
    answers = (answer(E4, ["Martin Jarvis"], minutes=752), answer(E1, [], status=nr.NO_RECORD))
    first = plan_repair(cat, PlanInputs(answers=answers))
    return plan_repair(cat, PlanInputs(answers=answers, approve=(approval(first, E4),)))


def test_the_report_round_trips_and_its_hash_covers_hardcovers_answers():
    plan = _sample_plan()
    text = nr.serialize_report(plan, generated_at="2026-12-14T00:00:00+00:00", database="db", hardcover_requests=4)
    report = nr.parse_report(text)
    assert report.operations == tuple(plan.operations())
    assert report.inputs == PlanInputs(
        answers=tuple(sorted(plan.inputs.answers, key=lambda a: a.edition_id)),
        approve=plan.inputs.approve,
    )
    payload = json.loads(text)
    assert payload["summary"]["hardcover_requests"] == 4
    assert payload["summary"]["hardcover_answers"] == {
        "found": 1,
        "no_record": 1,
        "refused": 0,
        "failed": 0,
        "no_author": 0,
    }

    # Editing an answer (here: the narrator Hardcover named, or its provenance) breaks the hash.
    for field, value in (("narrators", ["Someone Else"]), ("narrators_from", "other_edition")):
        edited = json.loads(text)
        edited["inputs"]["answers"][-1][field] = value
        with pytest.raises(ReportError, match="edited"):
            nr.parse_report(json.dumps(edited))


@pytest.mark.parametrize("unlabelled", [False, True])
def test_a_length_from_an_edition_with_no_language_is_listed_and_not_filled(unlabelled):
    """Review of PR #318: the length is the selected edition's too. From an edition Hardcover
    gives no language it is as unverified as its narrators, and nobody approves a length."""
    cat = catalog({JARVIS: "Martin Jarvis"}, {(E4, JARVIS)}, editions={E4: edition(E4)})
    reply = answer(E4, ["Martin Jarvis"], minutes=752, unlabelled=unlabelled)

    plan = plan_repair(cat, PlanInputs(answers=(reply,)))

    held_back = plan.report_only.get("audio_minutes_from_unlabelled_edition", [])
    if not unlabelled:
        assert plan.operations() == [(nr.SET_AUDIO_MINUTES, E4, "752")]
        assert [row["edition_id"] for row in plan.sections["audio_minutes_filled"]] == [E4]
        assert held_back == []
        return
    assert plan.operations() == []
    assert plan.sections["audio_minutes_filled"] == []
    assert held_back == [
        {
            "edition_id": E4,
            "work_id": edition(E4).work_id,
            "title": TITLES[E4],
            "audio_minutes": 752,
            "selected_isbn": reply.selected_isbn,
            "reason": "the length is of an edition Hardcover gives no language; it is not filled",
        }
    ]


def test_an_answer_says_it_came_from_an_unlabelled_edition_only_when_it_did():
    """GH #304. The key is written only when true, so a report made before it existed reads
    and hashes as it did; in a new report it is part of the hash like the rest of the answer."""
    plain = answer(E4, ["Martin Jarvis"], minutes=752)
    unlabelled = answer(E4, ["Martin Jarvis"], minutes=752, unlabelled=True)

    assert "selected_is_unlabelled" not in plain.to_json()
    assert unlabelled.to_json()["selected_is_unlabelled"] is True
    assert Answer.from_json(plain.to_json()) == plain
    assert Answer.from_json(unlabelled.to_json()) == unlabelled
    assert Answer.from_json(plain.to_json()).selected_is_unlabelled is False
    with pytest.raises(ReportError, match="selected_is_unlabelled"):
        Answer.from_json({**plain.to_json(), "selected_is_unlabelled": "yes"})

    cat = catalog({}, set(), editions={E4: edition(E4)})
    text = nr.serialize_report(
        plan_repair(cat, PlanInputs(answers=(unlabelled,))), generated_at="2026-12-24T00:00:00+00:00", database="db"
    )
    assert nr.parse_report(text).inputs.answers == (unlabelled,)
    edited = json.loads(text)
    del edited["inputs"]["answers"][0]["selected_is_unlabelled"]  # would turn the fill into a verified one
    with pytest.raises(ReportError, match="edited"):
        nr.parse_report(json.dumps(edited))


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p.update(tool="author-credit-repair-203"),
        lambda p: p.update(format_version=2),
        lambda p: p["operations"].append(["drop_everything"]),
        lambda p: p["operations"].append(p["operations"][0]),
        lambda p: p["inputs"]["answers"][0].update(status="maybe"),
        lambda p: p["inputs"]["approve"][0].pop(),
    ],
)
def test_a_report_that_is_not_this_tools_or_was_altered_is_refused(edit):
    payload = json.loads(nr.serialize_report(_sample_plan(), generated_at="t", database="db"))
    edit(payload)
    with pytest.raises(ReportError):
        nr.parse_report(json.dumps(payload))


def test_narrators_in_names_every_existing_row_and_no_new_one():
    plan = _sample_plan()
    assert nr.narrators_in(plan.operations()) == sorted({KOBNA, KOBNA_PLAIN, GUESS})


def test_parse_approve_file():
    content = f"# reviewed 2026-12-14\n{E4} replace 0123456789ab\n{E1} add ABCDEF012345  # extra reader\n\n"
    assert nr.parse_approve_file(content) == ((E1, "add", "abcdef012345"), (E4, "replace", "0123456789ab"))
    for bad in (f"{E4} replace\n", f"{E4} fill 0123456789ab\n", f"{E4} add aa\n{E4} replace bb\n"):
        with pytest.raises(PlanError):
            nr.parse_approve_file(bad)


@pytest.mark.parametrize("name", ["narrators", "links", "editions", "authors"])
def test_catalog_reads_name_their_columns_and_no_legacy_table(name):
    sql = str(nr.catalog_statements()[name].compile(dialect=postgresql.dialect()))
    assert "*" not in sql
    for table in ("narrator_styles", "author_styles", " styles"):
        assert table not in sql


def test_the_audiobook_filter_is_format_ilike_audio():
    sql = str(nr.catalog_statements()["editions"].compile(dialect=postgresql.dialect()))
    assert "editions.format ILIKE" in sql


# --- asking Hardcover -------------------------------------------------------------------------------


def _credit(name: str, role: str = "Author") -> dict:
    return {"author": {"name": name}, "contribution": role}


def _hc_edition(
    isbn: str, users: int, narrator: str | None, *, title: str = "Good Omens", seconds: int = 45120
) -> dict:
    credits = [_credit("Neil Gaiman")] + ([_credit(narrator, "Narrator")] if narrator else [])
    return {
        "title": title,
        "isbn_13": isbn,
        "edition_format": "Audio CD",
        "pages": None,
        "audio_seconds": seconds,
        "release_date": "2006-01-01",
        "users_count": users,
        "country": None,
        "language": {"code2": "en"},
        "reading_format": {"format": "Listened"},
        "contributions": credits,
    }


def _replies(title: str, author: str, editions: list[dict]) -> list[dict]:
    hit = {"document": {"id": "1", "title": title, "author_names": [author], "users_read_count": 10}}
    book = {
        "title": title,
        "description": "",
        "pages": 300,
        "release_date": "1990-01-01",
        "contributions": [_credit(author)],
        "moods": [],
        "genres": [],
        "editions": editions,
        "audio_editions": editions,
    }
    return [{"data": {"search": {"results": {"hits": [hit]}}}}, {"data": {"books": [book]}}]


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _scout(replies: list[dict]):
    scout = md_scout.HardcoverScout(api_key="replayed")
    sent: list[dict] = []

    def make_request(method, url, **kwargs):
        sent.append(kwargs.get("json") or {})
        return replies.pop(0) if replies else {}

    scout._make_request = make_request
    return scout, sent


def test_hardcover_is_asked_with_the_editions_isbn_paced_counted_and_its_provenance_kept():
    jarvis = _hc_edition("9781481525497", 16, "Martin Jarvis")
    radio = _hc_edition("9781787535909", 60, None, title="Good Omens: The BBC Radio 4 Dramatisation", seconds=15540)
    radio["contributions"].append(_credit("Dirk Maggs", "Adapter"))
    replies = _replies("Good Omens", "Neil Gaiman", [radio, jarvis]) * 2
    scout, sent = _scout(replies)
    clock = _Clock()
    editions = {
        E4: AudioEdition(uid(1), "Good Omens", "Neil Gaiman", "9781787535909", None),  # owns the dramatisation
        E3: AudioEdition(uid(2), "Good Omens", "Neil Gaiman", "", None),
    }

    answers, requests = nr.ask_hardcover(editions, scout, interval=1.0, sleep=clock.sleep, clock=clock)

    assert requests == 4 == len(sent)
    assert clock.slept == [1.0, 1.0, 1.0]  # no gap was taken by anything else
    by_edition = {a.edition_id: a for a in answers}
    # The ISBN keeps its own edition, which credits no reader: none is borrowed.
    assert by_edition[E4].narrators == ()
    assert (by_edition[E4].selected_isbn, by_edition[E4].selected_is_production) == ("9781787535909", True)
    assert by_edition[E4].audio_minutes == 259
    # With no ISBN, the reading, with its own credit.
    assert by_edition[E3].narrators == ("Martin Jarvis",)
    assert by_edition[E3].narrators_from == md_scout.SELECTED_EDITION
    assert (by_edition[E3].selected_isbn, by_edition[E3].selected_is_production) == ("9781481525497", False)
    assert {a.status for a in answers} == {nr.FOUND}


def test_an_answer_from_an_edition_with_no_language_carries_that_and_is_not_a_verified_fill():
    """GH #304: every audio edition of the book is unlabelled, so the scout falls back to
    one. Its narrator is offered for approval, never added unreviewed."""
    reading = {**_hc_edition("9781481525497", 16, "Martin Jarvis"), "language": None}
    replies = _replies("Good Omens", "Neil Gaiman", [])
    replies[1]["data"]["books"][0].update(unlabelled_editions=[reading], audio_editions=[reading])
    scout, _sent = _scout(replies)
    clock = _Clock()
    editions = {E3: AudioEdition(uid(2), "Good Omens", "Neil Gaiman", "", None)}

    (reply,), _requests = nr.ask_hardcover(editions, scout, interval=1.0, sleep=clock.sleep, clock=clock)

    assert (reply.status, reply.narrators, reply.narrators_from) == (
        nr.FOUND,
        ("Martin Jarvis",),
        md_scout.SELECTED_EDITION,
    )
    assert (reply.selected_isbn, reply.selected_is_production, reply.selected_is_unlabelled) == (
        "9781481525497",
        False,
        True,
    )
    plan = plan_repair(catalog({}, set(), editions=editions), PlanInputs(answers=(reply,)))
    assert ops(plan, nr.ADD_NARRATOR) == []
    assert [d["class"] for d in plan.report_only["disagreements_not_approved"]] == [nr.FILL_UNVERIFIED]


def test_hardcover_answers_another_book_refused_nothing_no_record_a_failure_failed():
    editions = {E4: AudioEdition(uid(1), "Good Omens", "Neil Gaiman", "", None)}
    # The searches find only another author's book: since GH #230 the scout does not fetch a
    # book the guard would refuse, so that is no record (the title search, then the title and
    # the author, answered here with no hits).
    other = _replies("Good Omens", "Somebody Else", [_hc_edition("9781481525497", 16, "X Y")])
    scout, sent = _scout([other[0], {"data": {"search": {"results": {"hits": []}}}}])
    [elsewhere], _n = nr.ask_hardcover(editions, scout, interval=0)
    assert elsewhere.status == nr.NO_RECORD and elsewhere.narrators == () and len(sent) == 2

    # A record the scout takes and the guard refuses: a subtitle match that lists nobody.
    longer = _replies("Good Omens: The Nice and Accurate Prophecies", "", [_hc_edition("9781481525497", 16, "X Y")])
    longer[0]["data"]["search"]["results"]["hits"][0]["document"]["author_names"] = []
    longer[0]["data"]["search"]["results"]["found"] = 1
    longer[1]["data"]["books"][0]["contributions"] = []
    scout, _sent = _scout(longer)
    [refused], _n = nr.ask_hardcover(editions, scout, interval=0)
    assert refused.status == nr.REFUSED and refused.narrators == ()
    assert refused.detail.startswith("subtitle match: the record lists no author")

    empty, _sent = _scout([{"data": {"search": {"results": {"hits": []}}}}])
    [none], _n = nr.ask_hardcover(editions, empty, interval=0)
    assert none.status == nr.NO_RECORD

    # An outage or a bad key: the scout's request seam answers {} and the scout raises.
    down, _sent = _scout([])
    [failed], requests = nr.ask_hardcover(editions, down, interval=0)
    assert failed.status == nr.FAILED
    assert "SourceUnavailableError" in failed.detail
    assert requests == 1

    no_author = {E4: AudioEdition(uid(1), "Good Omens", "", "", None)}
    scout, sent = _scout([])
    [skipped], requests = nr.ask_hardcover(no_author, scout, interval=0)
    assert skipped.status == nr.NO_AUTHOR and requests == 0 and sent == []


def test_the_approve_help_names_the_line_the_parser_reads():
    help_text = " ".join(nr.build_parser().format_help().split())
    assert "<edition_id> <fill_unverified|add|replace> <digest>" in help_text


def test_a_hardcover_record_whose_lookup_did_not_finish_is_a_failure():
    """GH #230 / PR #331 review: the scout keeps page 1's pick when its second search gets no
    answer (`lookup_incomplete`). The repair reports that as a failure, never as found."""
    scout, _sent = _scout(_replies("Good Omens", "Neil Gaiman", [_hc_edition("9781481525497", 16, "Martin Jarvis")]))
    real_search = scout.search
    scout.search = lambda *args, **kwargs: {**real_search(*args, **kwargs), "lookup_incomplete": True}
    editions = {E4: AudioEdition(uid(1), "Good Omens", "Neil Gaiman", "", None)}

    [answer], _n = nr.ask_hardcover(editions, scout, interval=0)

    assert answer.status == nr.FAILED and answer.narrators == ()
    assert "did not finish" in answer.detail
