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
    LookupConflict,
    WorkMergeComposition,
    WorksMergeCluster,
    WorksMergeClusters,
    WorkStats,
    applyable_works_merge_clusters,
    lookup_rule_pairs,
    plan_works_merge_clusters,
    render_works_merge_apply_report,
    works_merge_tokens,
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
    """The pair test is `two_phase.title_match`, and the author test `two_phase._author_key`:
    changing the lookup's rule changes what the merge tool detects."""
    a, b = _ids(2)
    rows = [(a, "Glass Orchard", "Mara Ellison"), (b, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison")]
    assert len(lookup_rule_pairs(rows).applyable) == 1

    monkeypatch.setattr(two_phase, "title_match", lambda *_titles: None)
    assert lookup_rule_pairs(rows).applyable == []
    monkeypatch.undo()

    monkeypatch.setattr(two_phase, "_author_key", lambda name: name)
    c, d = _ids(2)
    spelled_apart = [(c, "The Salt Clock", "R.T. Vance"), (d, "The Salt Clock (Lanternfall, #1)", "RT Vance")]
    assert lookup_rule_pairs(spelled_apart).applyable == []


def test_a_pair_matched_by_a_part_of_the_rule_the_tool_does_not_name_is_never_applyable(monkeypatch):
    """PR #306 review: the lookup's rule will also drop a kind-of-book label ("X" / "X: A
    Novel"). This tool merges on a lookup match, with a `why:` line written for a series
    label. A part of the rule it does not name itself must be listed, not merged; with today's
    rule there is none, so a made-up third part stands in."""
    real = two_phase.title_match

    def with_a_third_part(title_a, title_b):
        if {title_a, title_b} == {"Glass Orchard", "Glass Orchard: A Novel"}:
            return two_phase.TitleMatch("without_kind_label", "Glass Orchard", ": A Novel")
        return real(title_a, title_b)

    monkeypatch.setattr(two_phase, "title_match", with_a_third_part)
    bare, kind, labelled = _ids(3)
    titles = {bare: "Glass Orchard", kind: "Glass Orchard: A Novel", labelled: "Glass Orchard (The Tidewrights, #1)"}
    found = lookup_rule_pairs((wid, title, "Mara Ellison") for wid, title in titles.items())

    # The series-label pair is applyable as before; the other pair takes no part in its group.
    assert found.applyable == [tuple(sorted((bare, labelled), key=str))]
    assert found.conflict_groups == []
    assert found.other_label == [(bare, kind)]
    assert found.details[frozenset((bare, kind))] == (
        "without_kind_label: 'Glass Orchard' is 'Glass Orchard: A Novel' without ': A Novel'; author 'Mara Ellison'"
    )

    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_pairs=found.applyable,
        lookup_other_label_pairs=found.other_label,
        pair_details={"works_lookup_rule": found.details, "works_lookup_rule_other_label": found.details},
        stats_by_work={wid: _stats(wid, title) for wid, title in titles.items()},
    )
    assert {wid for c in applyable_works_merge_clusters(clusters) for wid in c.work_ids} == {bare, labelled}
    (other,) = clusters.lookup_rule_other_label
    assert other.class_name == "works_lookup_rule_other_label"
    assert other.work_ids == sorted((bare, kind), key=str)
    assert other.reasons == [
        f"{bare} + {kind}: works_lookup_rule_other_label (without_kind_label: 'Glass Orchard' is "
        "'Glass Orchard: A Novel' without ': A Novel'; author 'Mara Ellison')"
    ]
    report = render_works_merge_apply_report(clusters, [])
    assert "=== works_lookup_rule_other_label (1)  (NEVER APPLIED — operator triage only) ===" in report.splitlines()
    assert clusters.summary()["works_lookup_rule_other_label"] == 1


def test_todays_rule_gives_no_other_label_pair():
    a, b, c = _ids(3)
    rows = [
        (a, "Glass Orchard", "Mara Ellison"),
        (b, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison"),
        (c, "the glass orchard!", "Mara Ellison"),
    ]
    assert lookup_rule_pairs(rows).other_label == []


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

LOOKUP, FEED, CONFLICT = "works_lookup_rule", "works_detected_duplicates", "works_lookup_rule_conflict"


def _conflict(work_ids, pairs, different_books) -> LookupConflict:
    return LookupConflict(work_ids=sorted(work_ids, key=str), pairs=list(pairs), different_books=list(different_books))


def _clusters(titles: dict[UUID, str] | None = None, *, tropes: dict[UUID, int] | None = None, **given):
    """`plan_works_merge_clusters` over the pairs given; every work named gets stats (its
    title from `titles`, its justified trope links from `tropes`)."""
    ids = {
        wid
        for value in given.values()
        if isinstance(value, list)
        for pair in value
        if isinstance(pair, tuple)
        for wid in pair
    }
    ids |= {wid for conflict in given.get("lookup_conflicts", ()) for wid in conflict.work_ids}
    stats = {
        wid: _stats(wid, (titles or {}).get(wid, "irrelevant"), trope_links=(tropes or {}).get(wid, 0)) for wid in ids
    }
    defaults = {
        "same_isbn_pairs": [],
        "same_identity_pairs": [],
        "detected_duplicate_pairs": [],
        "fuzzy_pairs": [],
        "stats_by_work": stats,
    }
    return plan_works_merge_clusters(**{**defaults, **given})


def test_a_lookup_pair_is_an_applyable_cluster_of_its_own_class_with_its_reason():
    a, b = _ids(2)
    detail = "title_without_label: 'Glass Orchard' is 'Glass Orchard (The Tidewrights, #1)' without its trailing label"
    clusters = _clusters(lookup_rule_pairs=[(a, b)], pair_details={LOOKUP: {frozenset((a, b)): detail}})

    assert clusters.summary()["works_lookup_rule"] == 1
    cluster = clusters.lookup_rule[0]
    assert cluster.class_name == "works_lookup_rule"
    assert cluster.work_ids == [a, b]
    assert cluster.reasons == [f"{a} + {b}: works_lookup_rule ({detail})"]
    assert cluster.evidence_classes == ["works_lookup_rule"]
    assert applyable_works_merge_clusters(clusters) == [cluster]


@pytest.mark.parametrize(
    "stronger, expected_class, expected_field",
    [
        ("same_isbn_pairs", "works_same_isbn", "same_isbn"),
        ("same_identity_pairs", "works_same_identity", "same_identity"),
    ],
)
def test_a_pair_also_found_by_a_stronger_class_is_filed_there_and_states_both(stronger, expected_class, expected_field):
    a, b = _ids(2)
    clusters = _clusters(
        **{stronger: [(a, b)]}, lookup_rule_pairs=[(b, a)], pair_details={LOOKUP: {frozenset((a, b)): "x"}}
    )

    assert clusters.lookup_rule == []
    (cluster,) = getattr(clusters, expected_field)
    assert cluster.reasons == sorted([f"{a} + {b}: {expected_class}", f"{a} + {b}: works_lookup_rule (x)"])


def test_a_lookup_pair_that_is_also_in_the_feed_is_marked_as_mixed_evidence():
    """PR #303 review: a pair joined by a lookup match AND a feed row was filed under
    works_lookup_rule with one `why:` line and looked like a pure lookup cluster. Both classes
    are stated, with the feed row's source and titles."""
    a, b = _ids(2)
    pair = frozenset((a, b))
    clusters = _clusters(
        detected_duplicate_pairs=[(a, b)],
        lookup_rule_pairs=[(a, b)],
        pair_details={LOOKUP: {pair: "why"}, FEED: {pair: "source=operator; 'Hollow Tide' + 'Hollow Tide 2'"}},
    )

    assert clusters.detected_duplicates == []
    (cluster,) = clusters.lookup_rule
    assert cluster.evidence_classes == [LOOKUP, FEED]
    assert cluster.reasons == [
        f"{a} + {b}: works_detected_duplicates (source=operator; 'Hollow Tide' + 'Hollow Tide 2')",
        f"{a} + {b}: works_lookup_rule (why)",
    ]
    lines = db_.cluster_lines(cluster)
    assert "    MIXED EVIDENCE: works_lookup_rule + works_detected_duplicates" in lines


def test_every_edge_of_a_mixed_cluster_states_its_own_class():
    a, b, c = _ids(3)
    clusters = _clusters(
        same_identity_pairs=[(a, b)], lookup_rule_pairs=[(b, c)], pair_details={LOOKUP: {frozenset((b, c)): "why"}}
    )

    (cluster,) = clusters.same_identity
    assert cluster.work_ids == [a, b, c]
    assert cluster.reasons == [f"{a} + {b}: works_same_identity", f"{b} + {c}: works_lookup_rule (why)"]
    assert cluster.evidence_classes == ["works_same_identity", LOOKUP]
    assert clusters.lookup_rule == []


def test_a_cluster_of_one_class_is_not_marked_mixed():
    a, b = _ids(2)
    (cluster,) = _clusters(lookup_rule_pairs=[(a, b)]).lookup_rule

    assert not any("MIXED" in line for line in db_.cluster_lines(cluster))


def test_the_summary_names_every_class_when_empty():
    assert WorksMergeClusters().summary() == {
        "works_same_isbn": 0,
        "works_same_isbn_title_mismatch": 0,
        "works_same_identity": 0,
        "works_lookup_rule": 0,
        "works_lookup_rule_conflict": 0,
        "works_lookup_rule_other_label": 0,
        "works_conflict_blocked": 0,
        "works_detected_duplicates": 0,
        "works_fuzzy_report_only": 0,
        "ignored_self_detections": 0,
    }


# --- a conflict is never hidden, and never merged through another class (PR #303 review) --------

BARE, VOLUME_ONE, VOLUME_TWO = "Hollow Tide", "Hollow Tide (Marrow Coast, #1)", "Hollow Tide (Marrow Coast, #2)"


def _hollow_tide(**extra):
    """A bare title beside two volumes of it, one author: the lookup's conflict group."""
    bare, first, second = _ids(3)
    titles = {bare: BARE, first: VOLUME_ONE, second: VOLUME_TWO}
    found = lookup_rule_pairs((wid, title, "Mara Ellison") for wid, title in titles.items())
    return (bare, first, second), titles, found


def test_the_lookup_gives_a_conflict_group_its_members_its_pairs_and_the_two_different_books():
    (bare, first, second), _titles, found = _hollow_tide()

    (group,) = found.conflict_groups
    assert group.work_ids == [bare, first, second]
    assert _pairs(group.pairs) == {frozenset((bare, first)), frozenset((bare, second))}
    assert group.different_books == [(first, second)]
    assert found.applyable == []
    assert _pairs(found.conflicts) == _pairs(group.pairs)


def test_a_conflict_lists_every_member_when_a_feed_row_already_joins_two_of_them():
    """PR #303 review, first probed case: with a feed row (volume two -> the bare copy) the
    pair (bare, volume two) sat inside the feed's applyable cluster and was dropped from the
    conflict section, which then showed {bare, volume one} with one `why:` line: a clean pair
    to the reader. The conflict is the lookup's whole group, whatever else joins its works."""
    (bare, first, second), titles, found = _hollow_tide()
    clusters = _clusters(
        titles,
        detected_duplicate_pairs=[(second, bare)],
        lookup_conflicts=found.conflict_groups,
        pair_details={CONFLICT: found.details, FEED: {frozenset((bare, second)): "source=deep_pass_redirect"}},
    )

    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == [bare, first, second]
    assert len(conflict.reasons) == 2 and all("works_lookup_rule_conflict (" in r for r in conflict.reasons)
    assert conflict.conflicts == [
        f"{first} and {second} are two different books by the lookup's rule: {VOLUME_ONE!r} / {VOLUME_TWO!r}"
    ]
    # The feed pair itself holds no two different books: it stays applyable, and says where it stands.
    (feed,) = clusters.detected_duplicates
    assert feed.work_ids == sorted((bare, second), key=str)
    assert feed.conflicts == []
    assert any("works_lookup_rule_conflict" in note for note in feed.notes)
    assert applyable_works_merge_clusters(clusters) == [feed]


@pytest.mark.parametrize("joined_by", ["detected_duplicate_pairs", "same_identity_pairs", "same_isbn_pairs"])
def test_a_cluster_that_holds_two_different_volumes_is_not_applyable_whatever_joined_it(joined_by):
    """PR #303 review, second probed case: feed rows (bare, volume one) and (bare, volume
    two) merged all three works, and the conflict section was empty."""
    (bare, first, second), titles, found = _hollow_tide()
    clusters = _clusters(
        titles,
        **{joined_by: [(bare, first), (second, bare)]},
        lookup_conflicts=found.conflict_groups,
        pair_details={CONFLICT: found.details},
    )

    assert applyable_works_merge_clusters(clusters) == []
    assert clusters.detected_duplicates == clusters.same_identity == clusters.same_isbn == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.class_name == "works_conflict_blocked"
    assert blocked.work_ids == [bare, first, second]
    assert len(blocked.reasons) == 2  # how it was joined is still stated
    assert blocked.conflicts == [
        f"{first} and {second} are two different books by the lookup's rule: {VOLUME_ONE!r} / {VOLUME_TWO!r}",
        # The bare copy would survive here, and could take either label.
        f"the survivor's title {BARE!r} has no series label and the other copies carry different ones: "
        f"{[VOLUME_ONE, VOLUME_TWO]}",
    ]
    assert not any("<- survivor" in line for line in db_.cluster_lines(blocked))
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == [bare, first, second]
    assert clusters.summary()["works_conflict_blocked"] == 1


def test_a_blocked_cluster_does_not_hide_another_report_only_pair_of_its_works():
    """Report-only pairs are dropped only when their works are MERGING together; a blocked
    cluster merges nothing."""
    (bare, first, second), titles, found = _hollow_tide()
    clusters = _clusters(
        titles,
        detected_duplicate_pairs=[(bare, first), (bare, second)],
        fuzzy_pairs=[(first, second)],
        lookup_conflicts=found.conflict_groups,
    )

    assert [c.work_ids for c in clusters.fuzzy_report_only] == [sorted((first, second), key=str)]


def test_a_conflict_cannot_grow_an_applyable_cluster():
    a, b = _ids(2)
    (bare, first, second), titles, found = _hollow_tide()
    clusters = _clusters(
        titles,
        lookup_rule_pairs=[(a, b), (a, bare)],
        lookup_conflicts=found.conflict_groups,
        pair_details={CONFLICT: found.details},
    )

    assert {wid for c in applyable_works_merge_clusters(clusters) for wid in c.work_ids} == {a, b, bare}
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.class_name == "works_lookup_rule_conflict"
    assert set(conflict.work_ids) == {bare, first, second}
    assert clusters.summary()["works_lookup_rule_conflict"] == 1


# --- the survivor takes the one series label among the losers (PR #303 review) -------------------


@pytest.mark.parametrize(
    ("survivor", "losers", "expected"),
    [
        (BARE, [VOLUME_ONE], [VOLUME_ONE]),
        ("the hollow tide", [VOLUME_ONE], [VOLUME_ONE]),  # compared as the lookup folds titles
        (BARE, [VOLUME_ONE, "hollow tide (marrow coast #1)", BARE], [VOLUME_ONE]),  # one label, spelled twice
        (BARE, [VOLUME_ONE, VOLUME_TWO], [VOLUME_ONE, VOLUME_TWO]),
        (VOLUME_ONE, [BARE, VOLUME_TWO], []),  # the survivor has a label: nothing to take
        (BARE, [BARE, "Hollow Tide: A Novel"], []),
        (BARE, ["Glass Orchard (The Tidewrights, #1)"], []),  # another title's label is not this title's
        (BARE, ["Hollow Tide (Volume 2)", "Hollow Tide (Hollow Tide, #2)"], []),  # not recognised series labels
    ],
)
def test_the_labelled_forms_of_the_survivors_title_among_the_losers(survivor, losers, expected):
    assert db_.survivor_label_titles(survivor, losers) == expected


def _two_works(survivor_title: str, loser_title: str, **given):
    survivor, loser = _ids(2)
    clusters = _clusters(
        {survivor: survivor_title, loser: loser_title},
        tropes={survivor: 3},
        lookup_rule_pairs=[(survivor, loser)],
        **given,
    )
    (cluster,) = applyable_works_merge_clusters(clusters)
    return cluster, survivor, loser


def test_a_survivor_with_no_series_label_takes_the_one_labelled_title_among_the_losers():
    """PR #303 review: the merge kept the survivor's bare title and deleted the labelled one,
    the only record of the series until GH #300. With the label gone, the next dry run offered
    the bare survivor and the OTHER volume as a clean pair."""
    cluster, survivor, _loser = _two_works(BARE, VOLUME_ONE)

    assert db_.survivor_title_plan(cluster) == (BARE, VOLUME_ONE)
    comp = WorkMergeComposition(
        cluster=cluster, survivor_id=survivor, loser_ids=[], survivor_title=BARE, retitle=VOLUME_ONE
    )
    assert works_merge_tokens([comp]) >= {f"retitle_survivor:{(survivor, BARE, VOLUME_ONE)}"}
    assert not any(token.startswith("keep_title:") for token in works_merge_tokens([comp]))
    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])
    assert f"    survivor takes title {VOLUME_ONE!r} (was {BARE!r})" in report.splitlines()


@pytest.mark.parametrize(
    ("survivor_title", "loser_title"), [(VOLUME_ONE, BARE), (BARE, "hollow tide"), (BARE, "Hollow Tide: A Novel")]
)
def test_a_survivor_keeps_its_title_when_it_has_a_label_or_no_loser_has_one(survivor_title, loser_title):
    cluster, survivor, _loser = _two_works(survivor_title, loser_title)

    assert db_.survivor_title_plan(cluster) == (survivor_title, None)
    comp = WorkMergeComposition(cluster=cluster, survivor_id=survivor, loser_ids=[], survivor_title=survivor_title)
    assert works_merge_tokens([comp]) >= {f"keep_title:{(survivor, survivor_title)}"}
    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])
    assert f"    survivor keeps title {survivor_title!r}" in report.splitlines()


@pytest.mark.parametrize(
    ("reviewed", "fresh"),
    [
        ((BARE, VOLUME_ONE), (BARE, VOLUME_TWO)),  # the loser's title changed
        ((BARE, VOLUME_ONE), ("Hollow Tides", VOLUME_ONE)),  # the survivor's title changed
        ((BARE, VOLUME_ONE), (BARE, None)),  # the label is gone: the survivor would keep the bare title
        ((BARE, None), (BARE, VOLUME_ONE)),  # a label appeared
        ((BARE, None), ("Hollow Tides", None)),
    ],
)
def test_any_change_to_the_title_the_survivor_ends_with_is_drift(reviewed, fresh):
    """The gate refuses on a token it has not reviewed. Whichever title decision the fresh plan
    makes, it is a token, so a title changed between the dry run and the apply is never
    applied silently."""
    survivor = uuid4()
    cluster = WorksMergeCluster(class_name=LOOKUP, work_ids=[survivor], titles=["x"], survivor_id=survivor)

    def comp(title, retitle):
        return WorkMergeComposition(
            cluster=cluster, survivor_id=survivor, loser_ids=[], survivor_title=title, retitle=retitle
        )

    reviewed_tokens = works_merge_tokens([comp(*reviewed)])
    delta = db_.works_merge_delta(reviewed_tokens, [comp(*fresh)])

    assert len(delta) == 1 and next(iter(delta)).startswith(("retitle_survivor:", "keep_title:"))
    assert db_.works_merge_delta(reviewed_tokens, [comp(*reviewed)]) == set()


def test_losers_with_two_different_labels_make_the_cluster_report_only():
    """Which label would the survivor take? Not decidable, so nothing is retitled and nothing
    is merged. Three authors here, so the lookup itself sees no conflict: the feed joined them."""
    bare, first, second = _ids(3)
    titles = {bare: BARE, first: VOLUME_ONE, second: VOLUME_TWO}
    clusters = _clusters(titles, tropes={bare: 5}, detected_duplicate_pairs=[(bare, first), (bare, second)])

    assert applyable_works_merge_clusters(clusters) == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.survivor_id == bare
    assert blocked.conflicts == [
        f"the survivor's title {BARE!r} has no series label and the other copies carry different ones: "
        f"{[VOLUME_ONE, VOLUME_TWO]}"
    ]


def test_after_the_first_merge_the_other_volume_is_still_not_a_pair_of_the_survivor():
    """The two rounds of the review's sequence, on the pure functions. Round one: the operator
    promotes (bare, volume one) out of the conflict and the bare copy survives. Round two is
    planned from what round one leaves."""
    (bare, first, second), titles, found = _hollow_tide()
    round_one = _clusters(
        titles,
        tropes={bare: 5},
        detected_duplicate_pairs=[(bare, first)],
        lookup_conflicts=found.conflict_groups,
        pair_details={CONFLICT: found.details},
    )
    (promoted,) = applyable_works_merge_clusters(round_one)
    assert promoted.survivor_id == bare
    kept_title, new_title = db_.survivor_title_plan(promoted)
    assert (kept_title, new_title) == (BARE, VOLUME_ONE)

    after = [(bare, new_title, "Mara Ellison"), (second, VOLUME_TWO, "Mara Ellison")]
    round_two = lookup_rule_pairs(after)
    assert round_two.applyable == [] and round_two.conflict_groups == []

    # What happened before the retitle: the bare title survived, and the other volume paired with it.
    without_the_label = lookup_rule_pairs([(bare, kept_title, "Mara Ellison"), (second, VOLUME_TWO, "Mara Ellison")])
    assert without_the_label.applyable == [(bare, second)]


# --- what the reader of the report is shown (PR #303 review) -----------------------------------


def _report_for(survivor_title: str, loser_title: str) -> tuple[str, UUID, UUID]:
    survivor, loser = _ids(2)
    stats = {survivor: _stats(survivor, survivor_title, trope_links=3), loser: _stats(loser, loser_title)}
    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_pairs=[(survivor, loser)],
        pair_details={LOOKUP: {frozenset((survivor, loser)): "title_without_label: the detail"}},
        stats_by_work=stats,
    )
    return render_works_merge_apply_report(clusters, [], db_target="host/db"), survivor, loser


def test_the_report_has_a_section_for_each_class_and_states_each_pairs_reason():
    text, survivor, loser = _report_for("Glass Orchard (The Tidewrights, #1)", "Glass Orchard")
    lines = text.splitlines()

    assert "=== works_lookup_rule (1) ===" in lines
    assert "=== works_lookup_rule_conflict (0)  (NEVER APPLIED — operator triage only) ===" in lines
    assert "=== works_conflict_blocked (0)  (NEVER APPLIED — operator triage only) ===" in lines
    assert f"    why: {survivor} + {loser}: works_lookup_rule (title_without_label: the detail)" in lines
    assert "NOTE" not in text


def test_the_report_says_what_of_the_losers_is_dropped():
    """PR #303 review: the survivor's year, description and genres win and the losers' go with
    their rows, silently. One line in the header says so."""
    text, _survivor, _loser = _report_for("Glass Orchard", "Glass Orchard")

    (line,) = [line for line in text.splitlines() if line.startswith("kept from the survivor")]
    for word in (
        "title",
        "first-publication year",
        "description",
        "genres",
        "moods",
        "dropped",
        "survivor takes title",
    ):
        assert word in line


def test_each_work_shows_its_year_and_its_editions():
    """PR #303 review: title, trope count, enrichment time and an edition COUNT cannot tell a
    duplicate from another book with the same title."""
    a, b = _ids(2)
    stats = {
        a: WorkStats(a, "Glass Orchard", 2, None, 2, 2019, ["audiobook isbn=9780000000031", "ebook isbn=None"]),
        b: WorkStats(b, "Glass Orchard (The Tidewrights, #1)", 0, None, 0),
    }
    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        lookup_rule_pairs=[(a, b)],
        stats_by_work=stats,
    )
    lines = render_works_merge_apply_report(clusters, []).splitlines()

    assert (
        f"    {a}  'Glass Orchard'  year=2019 justified_tropes=2 deep_enriched_at=None "
        "editions=2 [audiobook isbn=9780000000031, ebook isbn=None] <- survivor"
    ) in lines
    assert (
        f"    {b}  'Glass Orchard (The Tidewrights, #1)'  year=None justified_tropes=0 deep_enriched_at=None editions=0 []"
        in lines
    )
    assert not any(line.startswith("    NOTE") for line in lines)  # one year known: no disagreement


def test_works_that_disagree_on_the_year_get_a_note():
    a, b = _ids(2)
    stats = {a: WorkStats(a, "Glass Orchard", 1, None, 0, 2019), b: WorkStats(b, "Glass Orchard", 0, None, 0, 2023)}
    clusters = plan_works_merge_clusters(
        same_isbn_pairs=[],
        same_identity_pairs=[(a, b)],
        detected_duplicate_pairs=[],
        fuzzy_pairs=[],
        stats_by_work=stats,
    )

    (cluster,) = clusters.same_identity
    assert cluster.notes == [
        "the works disagree on the first-publication year (2019, 2023): check they are the same book "
        "(the survivor's year is the one kept)"
    ]
    assert "    NOTE: " + cluster.notes[0] in render_works_merge_apply_report(clusters, []).splitlines()


@pytest.mark.parametrize(
    ("labelled", "noted"),
    [
        ("Glass Orchard (The Tidewrights, #0.5)", True),
        ("Glass Orchard (The Tidewrights, #1-3)", True),
        ("Glass Orchard (The Tidewrights, #2; Low Tide, #1.5)", True),
        ("Glass Orchard (The Tidewrights, #1)", False),
        ("Glass Orchard (The Tidewrights, #12)", False),
    ],
)
def test_a_label_whose_position_is_not_one_whole_number_gets_a_note(labelled, noted):
    cluster, _survivor, _loser = _two_works("Glass Orchard", labelled)

    expected = [f"the series position in {labelled!r} is not a single whole number: check these are the same volume"]
    assert cluster.notes == (expected if noted else [])


def test_a_report_only_cluster_is_never_tokenised():
    (bare, first, second), titles, found = _hollow_tide()
    clusters = _clusters(titles, lookup_conflicts=found.conflict_groups, pair_details={CONFLICT: found.details})
    text = render_works_merge_apply_report(clusters, [], db_target=None)

    assert "=== works_lookup_rule_conflict (1)  (NEVER APPLIED — operator triage only) ===" in text
    assert f"    CONFLICT: {first} and {second} are two different books by the lookup's rule: " in text
    assert "[works_merge] 0" in text
