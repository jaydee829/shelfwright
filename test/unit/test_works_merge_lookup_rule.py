"""Unit tests for the works-merge class `works_lookup_rule` (GH #285): two works the catalog
lookup (`two_phase.find_existing_work`) treats as one book are detected by the merge tool
itself, with the rule that matched stated per pair. Pure functions only; the dry-run → apply
round trip against Postgres is in test/integration/test_works_merge_apply.py.

Made-up books and authors throughout."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl.dedup_backfill import (
    LOOKUP_SAME_TITLE,
    LOOKUP_TITLE_WITHOUT_LABEL,
    WorksMergeClusters,
    WorkStats,
    applyable_works_merge_clusters,
    lookup_rule_pairs,
    plan_works_merge_clusters,
    render_works_merge_apply_report,
)


def _ids(count: int) -> list[UUID]:
    return sorted((uuid4() for _ in range(count)), key=str)


def _stats(work_id: UUID, title: str = "irrelevant", *, trope_links: int = 0) -> WorkStats:
    return WorkStats(
        work_id=work_id, title=title, justified_trope_links=trope_links, deep_enriched_at=None, edition_count=0
    )


def _pairs(pairs: list[tuple[UUID, UUID]]) -> set[frozenset]:
    return {frozenset(pair) for pair in pairs}


# --- the rule --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case, title_a, author_a, title_b, author_b, rule",
    [
        (
            "bare_and_labelled",
            "Glass Orchard",
            "Mara Ellison",
            "Glass Orchard (The Tidewrights, #1)",
            "Mara Ellison",
            LOOKUP_TITLE_WITHOUT_LABEL,
        ),
        (
            "labelled_listed_first",
            "Glass Orchard (The Tidewrights, #2)",
            "Mara Ellison",
            "Glass Orchard",
            "Mara Ellison",
            LOOKUP_TITLE_WITHOUT_LABEL,
        ),
        (
            "label_pair_across_author_punctuation",
            "The Salt Clock",
            "R.T. Vance",
            "The Salt Clock (Lanternfall, #1)",
            "RT Vance",
            LOOKUP_TITLE_WITHOUT_LABEL,
        ),
        (
            "label_pair_across_author_spacing",
            "Ninth Harbour (Low Tide, #3)",
            "Odile Le Marchant",
            "Ninth Harbour",
            "Odile LeMarchant",
            LOOKUP_TITLE_WITHOUT_LABEL,
        ),
        ("ampersand_for_and", "Ash & Anvil", "Mara Ellison", "Ash and Anvil", "Mara Ellison", LOOKUP_SAME_TITLE),
        ("leading_article", "The Brine Atlas", "Mara Ellison", "Brine Atlas", "Mara Ellison", LOOKUP_SAME_TITLE),
        ("accent_in_author", "Brine Atlas", "Renée Ostrander", "Brine Atlas", "Renee Ostrander", LOOKUP_SAME_TITLE),
    ],
)
def test_two_works_the_lookup_treats_as_one_book_are_a_pair_with_their_rule(
    case, title_a, author_a, title_b, author_b, rule
):
    a, b = _ids(2)
    found = lookup_rule_pairs([(a, title_a, author_a), (b, title_b, author_b)])

    assert _pairs(found.applyable) == {frozenset((a, b))}
    assert found.conflicts == []
    detail = found.details[frozenset((a, b))]
    assert detail.startswith(f"{rule}: ")
    # The reviewer reads the pair's own titles and author spellings in the reason.
    for text in {title_a, title_b, author_a, author_b}:
        assert repr(text) in detail


@pytest.mark.parametrize(
    "case, title_a, author_a, title_b, author_b",
    [
        ("subtitle_is_another_book", "Emberfall", "Mara Ellison", "Emberfall: Secret History", "Mara Ellison"),
        (
            "two_volumes_of_one_series",
            "Hollow Tide (Marrow Coast, #1)",
            "Mara Ellison",
            "Hollow Tide (Marrow Coast, #2)",
            "Mara Ellison",
        ),
        ("another_author", "Glass Orchard", "Mara Ellison", "Glass Orchard (The Tidewrights, #1)", "Tobin Marsh"),
        ("another_given_name", "Glass Orchard", "Mara Ellison", "Glass Orchard (The Tidewrights, #1)", "Cara Ellison"),
        ("self_named_second_volume", "Saltmarsh", "Mara Ellison", "Saltmarsh (Saltmarsh, #2)", "Mara Ellison"),
        ("label_worded_without_a_number_sign", "Cinderline", "Mara Ellison", "Cinderline (Book 2)", "Mara Ellison"),
        ("trailing_volume_number", "Hollow Tide", "Mara Ellison", "Hollow Tide 2", "Mara Ellison"),
        ("blank_author_names", "Glass Orchard", " ", "Glass Orchard (The Tidewrights, #1)", ""),
    ],
)
def test_two_different_books_are_never_a_pair(case, title_a, author_a, title_b, author_b):
    a, b = _ids(2)
    found = lookup_rule_pairs([(a, title_a, author_a), (b, title_b, author_b)])

    assert found.applyable == []
    assert found.conflicts == []
    assert found.details == {}


def test_the_rule_is_the_lookups_own_not_a_copy(monkeypatch):
    """The pair test is `two_phase._same_title` on `two_phase._title_keys`, and the author test
    `two_phase._author_key`: changing the lookup's rule changes what the merge tool detects."""
    a, b = _ids(2)
    rows = [(a, "Glass Orchard", "Mara Ellison"), (b, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison")]
    assert len(lookup_rule_pairs(rows).applyable) == 1

    monkeypatch.setattr(two_phase, "_same_title", lambda *_keys: False)
    assert lookup_rule_pairs(rows).applyable == []
    monkeypatch.undo()

    monkeypatch.setattr(two_phase, "_author_key", lambda name: name)
    c, d = _ids(2)
    spelled_apart = [(c, "The Salt Clock", "R.T. Vance"), (d, "The Salt Clock (Lanternfall, #1)", "RT Vance")]
    assert lookup_rule_pairs(spelled_apart).applyable == []


def test_two_author_rows_both_credited_on_both_copies_give_one_pair_naming_both_spellings():
    """The prod shape of "Don't Let the Forest In": two author rows that differ by punctuation,
    each credited on both copies."""
    a, b = _ids(2)
    rows = [
        (a, "The Salt Clock", "R.T. Vance"),
        (a, "The Salt Clock", "RT Vance"),
        (b, "The Salt Clock (Lanternfall, #1)", "RT Vance"),
        (b, "The Salt Clock (Lanternfall, #1)", "R.T. Vance"),
    ]
    found = lookup_rule_pairs(rows)

    assert found.applyable == [(a, b)]
    assert found.details[frozenset((a, b))] == (
        "title_without_label: 'The Salt Clock' is 'The Salt Clock (Lanternfall, #1)' without its trailing label; "
        "author 'R.T. Vance' / 'RT Vance'"
    )


def test_pairs_come_out_the_same_whatever_order_the_rows_arrive_in():
    a, b, c, d = _ids(4)
    rows = [
        (a, "Glass Orchard", "Mara Ellison"),
        (b, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison"),
        (c, "Brine Atlas", "Mara Ellison"),
        (d, "The Brine Atlas", "Mara Ellison"),
    ]
    forwards, backwards = lookup_rule_pairs(rows), lookup_rule_pairs(list(reversed(rows)))

    assert forwards.applyable == backwards.applyable == [(a, b), (c, d)]
    assert forwards.details == backwards.details


def test_three_spellings_of_one_book_are_all_pairs():
    a, b, c = _ids(3)
    rows = [
        (a, "Brine Atlas", "Mara Ellison"),
        (b, "The Brine Atlas", "Mara Ellison"),
        (c, "Brine Atlas (Low Tide, #1)", "Mara Ellison"),
    ]
    found = lookup_rule_pairs(rows)

    assert _pairs(found.applyable) == {frozenset((a, b)), frozenset((a, c)), frozenset((b, c))}
    assert found.conflicts == []


def test_a_bare_title_beside_two_volumes_is_a_conflict_and_never_applyable():
    """A bare "Hollow Tide" matches "Hollow Tide (Marrow Coast, #1)" and "... #2" by the lookup's rule,
    but the two volumes are different books. Joined transitively they would merge into one
    work, so neither pair is applyable."""
    bare, first, second = _ids(3)
    rows = [
        (bare, "Hollow Tide", "Mara Ellison"),
        (first, "Hollow Tide (Marrow Coast, #1)", "Mara Ellison"),
        (second, "Hollow Tide (Marrow Coast, #2)", "Mara Ellison"),
    ]
    found = lookup_rule_pairs(rows)

    assert found.applyable == []
    assert _pairs(found.conflicts) == {frozenset((bare, first)), frozenset((bare, second))}
    assert set(found.details) == _pairs(found.conflicts)


def test_a_conflict_reached_through_a_co_author_is_still_a_conflict():
    """The bare copy is credited to both authors, each volume to one of them: no author
    bucket holds all three, and the works would still chain into one cluster."""
    bare, first, second = _ids(3)
    rows = [
        (bare, "Hollow Tide", "Mara Ellison"),
        (bare, "Hollow Tide", "Tobin Marsh"),
        (first, "Hollow Tide (Marrow Coast, #1)", "Mara Ellison"),
        (second, "Hollow Tide (Marrow Coast, #2)", "Tobin Marsh"),
    ]
    found = lookup_rule_pairs(rows)

    assert found.applyable == []
    assert _pairs(found.conflicts) == {frozenset((bare, first)), frozenset((bare, second))}


def test_a_conflict_leaves_an_unrelated_pair_of_the_same_author_applyable():
    bare, first, second, other, other_labelled = _ids(5)
    rows = [
        (bare, "Hollow Tide", "Mara Ellison"),
        (first, "Hollow Tide (Marrow Coast, #1)", "Mara Ellison"),
        (second, "Hollow Tide (Marrow Coast, #2)", "Mara Ellison"),
        (other, "Glass Orchard", "Mara Ellison"),
        (other_labelled, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison"),
    ]
    found = lookup_rule_pairs(rows)

    assert _pairs(found.applyable) == {frozenset((other, other_labelled))}
    assert len(found.conflicts) == 2


# --- the detection query ---------------------------------------------------------------------


def test_detection_reads_three_named_columns_of_author_credits_only():
    """CLAUDE.md rule 11: column-explicit, no entity load of Work or Author."""
    statement = db_.author_credit_titles_select()
    compiled = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    assert " ".join(compiled.split()) == (
        "SELECT works.id, works.title, authors.name "
        "FROM work_contributors "
        "JOIN works ON works.id = work_contributors.work_id "
        "JOIN authors ON authors.id = work_contributors.author_id "
        "WHERE work_contributors.role = 'Author' "
        "ORDER BY works.id, authors.id"
    )


# --- clusters --------------------------------------------------------------------------------


def _clusters(**pairs) -> WorksMergeClusters:
    ids = {wid for value in pairs.values() if isinstance(value, list) for pair in value for wid in pair}
    defaults = {
        "same_isbn_pairs": [],
        "same_identity_pairs": [],
        "detected_duplicate_pairs": [],
        "fuzzy_pairs": [],
        "stats_by_work": {wid: _stats(wid) for wid in ids},
    }
    return plan_works_merge_clusters(**{**defaults, **pairs})


def test_a_lookup_pair_is_an_applyable_cluster_of_its_own_class_with_its_reason():
    a, b = _ids(2)
    detail = "title_without_label: 'Glass Orchard' is 'Glass Orchard (The Tidewrights, #1)' without its trailing label"
    clusters = _clusters(lookup_rule_pairs=[(a, b)], pair_details={frozenset((a, b)): detail})

    assert clusters.summary()["works_lookup_rule"] == 1
    cluster = clusters.lookup_rule[0]
    assert cluster.class_name == "works_lookup_rule"
    assert cluster.work_ids == [a, b]
    assert cluster.reasons == [f"{a} + {b}: works_lookup_rule ({detail})"]
    assert applyable_works_merge_clusters(clusters) == [cluster]


@pytest.mark.parametrize(
    "stronger, expected_class, expected_field",
    [
        ("same_isbn_pairs", "works_same_isbn", "same_isbn"),
        ("same_identity_pairs", "works_same_identity", "same_identity"),
    ],
)
def test_a_pair_also_found_by_a_stronger_class_is_reported_there(stronger, expected_class, expected_field):
    a, b = _ids(2)
    clusters = _clusters(**{stronger: [(a, b)]}, lookup_rule_pairs=[(b, a)], pair_details={frozenset((a, b)): "x"})

    assert clusters.lookup_rule == []
    (cluster,) = getattr(clusters, expected_field)
    assert cluster.reasons == [f"{a} + {b}: {expected_class}"]


def test_a_lookup_pair_that_is_also_in_the_feed_keeps_the_lookup_reason():
    """A feed row says a pair was promoted or redirected, not why the two are one book."""
    a, b = _ids(2)
    clusters = _clusters(
        detected_duplicate_pairs=[(a, b)], lookup_rule_pairs=[(a, b)], pair_details={frozenset((a, b)): "why"}
    )

    assert clusters.detected_duplicates == []
    assert [c.reasons for c in clusters.lookup_rule] == [[f"{a} + {b}: works_lookup_rule (why)"]]


def test_every_edge_of_a_mixed_cluster_states_its_own_class():
    a, b, c = _ids(3)
    clusters = _clusters(
        same_identity_pairs=[(a, b)], lookup_rule_pairs=[(b, c)], pair_details={frozenset((b, c)): "why"}
    )

    (cluster,) = clusters.same_identity
    assert cluster.work_ids == [a, b, c]
    assert cluster.reasons == [f"{a} + {b}: works_same_identity", f"{b} + {c}: works_lookup_rule (why)"]
    assert clusters.lookup_rule == []


def test_conflict_pairs_are_report_only_and_cannot_grow_an_applyable_cluster():
    a, b, bare, first, second = _ids(5)
    clusters = _clusters(
        lookup_rule_pairs=[(a, b), (a, bare)],
        lookup_rule_conflict_pairs=[(bare, first), (bare, second)],
        pair_details={frozenset((bare, first)): "one", frozenset((bare, second)): "two"},
    )

    assert {wid for c in applyable_works_merge_clusters(clusters) for wid in c.work_ids} == {a, b, bare}
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.class_name == "works_lookup_rule_conflict"
    assert set(conflict.work_ids) == {bare, first, second}
    assert len(conflict.reasons) == 2
    assert clusters.summary()["works_lookup_rule_conflict"] == 1


def test_the_summary_names_both_new_classes_when_empty():
    assert WorksMergeClusters().summary() == {
        "works_same_isbn": 0,
        "works_same_isbn_title_mismatch": 0,
        "works_same_identity": 0,
        "works_lookup_rule": 0,
        "works_lookup_rule_conflict": 0,
        "works_detected_duplicates": 0,
        "works_fuzzy_report_only": 0,
        "ignored_self_detections": 0,
    }


# --- the report ------------------------------------------------------------------------------


def _report_for(survivor_title: str, loser_title: str) -> tuple[str, UUID, UUID]:
    survivor, loser = _ids(2)
    stats = {survivor: _stats(survivor, survivor_title, trope_links=3), loser: _stats(loser, loser_title)}
    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_pairs=[(survivor, loser)],
        pair_details={frozenset((survivor, loser)): "title_without_label: the detail"},
        stats_by_work=stats,
    )
    return render_works_merge_apply_report(clusters, [], db_target="host/db"), survivor, loser


def test_the_report_has_a_section_for_each_new_class_and_states_each_pairs_reason():
    text, survivor, loser = _report_for("Glass Orchard (The Tidewrights, #1)", "Glass Orchard")
    lines = text.splitlines()

    assert "=== works_lookup_rule (1) ===" in lines
    assert "=== works_lookup_rule_conflict (0)  (NEVER APPLIED — operator triage only) ===" in lines
    assert f"    why: {survivor} + {loser}: works_lookup_rule (title_without_label: the detail)" in lines
    # The labelled title survives: nothing to warn about.
    assert "series label" not in text


def test_the_report_says_so_when_the_merge_deletes_the_only_title_carrying_the_series_label():
    """The survivor is picked by enrichment, not by title. When it is the bare copy, the
    labelled title goes with the deleted work, and until series are stored (GH #300) the label
    is the only record of the series."""
    text, _survivor, _loser = _report_for("Glass Orchard", "Glass Orchard (The Tidewrights, #1)")

    (note,) = [line for line in text.splitlines() if line.startswith("    NOTE")]
    assert "'Glass Orchard (The Tidewrights, #1)'" in note
    assert "no series label" in note
    assert "#300" in note


def test_a_report_only_cluster_gets_no_series_label_note():
    bare, first, second = _ids(3)
    stats = {
        bare: _stats(bare, "Hollow Tide", trope_links=5),
        first: _stats(first, "Hollow Tide (Marrow Coast, #1)"),
        second: _stats(second, "Hollow Tide (Marrow Coast, #2)"),
    }
    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_conflict_pairs=[(bare, first), (bare, second)],
        pair_details={},
        stats_by_work=stats,
    )
    text = render_works_merge_apply_report(clusters, [], db_target=None)

    assert "=== works_lookup_rule_conflict (1)  (NEVER APPLIED — operator triage only) ===" in text
    assert "NOTE" not in text
    assert "[works_merge] 0" in text  # nothing of a report-only class is tokenised
