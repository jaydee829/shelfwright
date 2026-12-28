"""Unit tests for the works-merge class `works_lookup_rule` (GH #285): two works the catalog
lookup (`two_phase.find_existing_work`) treats as one book are detected by the merge tool
itself, with the rule that matched stated per pair. Pure functions only; the dry-run → apply
round trip against Postgres is in test/integration/test_works_merge_apply.py.

Made-up books and authors throughout."""

from __future__ import annotations

from types import SimpleNamespace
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


KIND_WHY = "without_kind_label: 'Glass Orchard' is 'Glass Orchard: A Novel' without ': A Novel'; author 'Mara Ellison'"


def test_a_kind_label_pair_is_listed_with_its_kind_and_never_applyable():
    """GH #285, the item held until both PRs met: the lookup's rule drops a kind-of-book label
    ("X" / "X: A Novel"). This tool merges on a lookup match, with a `why:` line written for a
    series label; the label may as well name another book ("X: Stories"). The pair is filed
    under works_lookup_rule_other_label with the kind and the dropped text, and merged never.
    The series-label pair of the same bare work is applyable as before."""
    bare, kind, labelled = _ids(3)
    titles = {bare: "Glass Orchard", kind: "Glass Orchard: A Novel", labelled: "Glass Orchard (The Tidewrights, #1)"}
    rows = [(wid, title, "Mara Ellison") for wid, title in titles.items()]
    found = lookup_rule_pairs(rows)

    assert two_phase.WITHOUT_KIND_LABEL not in db_.APPLYABLE_LOOKUP_KINDS
    assert found.applyable == [tuple(sorted((bare, labelled), key=str))]
    assert found.conflict_groups == []
    assert found.other_label == [(bare, kind)]
    assert found.details[frozenset((bare, kind))] == KIND_WHY
    assert found.details[frozenset((bare, labelled))].startswith("title_without_label: 'Glass Orchard' is ")

    clusters = _plan(rows)

    assert {wid for c in applyable_works_merge_clusters(clusters) for wid in c.work_ids} == {bare, labelled}
    (other,) = clusters.lookup_rule_other_label
    assert other.class_name == "works_lookup_rule_other_label"
    assert other.work_ids == sorted((bare, kind), key=str)
    assert other.reasons == [f"{bare} + {kind}: works_lookup_rule_other_label ({KIND_WHY})"]
    report = render_works_merge_apply_report(clusters, [])
    lines = report.splitlines()
    assert "=== works_lookup_rule_other_label (1)  (NEVER APPLIED — operator triage only) ===" in lines
    assert f"    why: {bare} + {kind}: works_lookup_rule_other_label ({KIND_WHY})" in lines
    assert clusters.summary()["works_lookup_rule_other_label"] == 1
    assert clusters.conflict_blocked == []


def test_a_kind_label_pair_alone_gives_nothing_to_apply():
    bare, kind = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (kind, "Glass Orchard: Stories", "Mara Ellison")]

    clusters = _plan(rows)

    assert applyable_works_merge_clusters(clusters) == []
    assert [c.work_ids for c in clusters.lookup_rule_other_label] == [sorted((bare, kind), key=str)]
    assert clusters.summary()["works_lookup_rule"] == 0


def test_a_kind_label_pair_beside_two_volumes_leaves_the_conflict_as_it_is():
    """A bare title, its ": A Novel" copy and two volumes. The conflict is the bare title and
    the two volumes, whole; the kind pair is listed beside it and joins neither that group nor
    any applyable cluster (a labelled title and a volume are no pair by the rule)."""
    (bare, first, second), rows = _hollow_tide()
    (kind,) = _ids(1)
    rows = [*rows, (kind, f"{BARE}: A Novel", "Mara Ellison")]
    found = lookup_rule_pairs(rows)

    (group,) = found.conflict_groups
    assert group.work_ids == sorted((bare, first, second), key=str)
    assert [frozenset(pair) for pair in group.different_books] == [frozenset((first, second))]
    assert found.applyable == []
    assert [frozenset(pair) for pair in found.other_label] == [frozenset((bare, kind))]

    clusters = _plan(rows)

    assert applyable_works_merge_clusters(clusters) == []
    assert [c.work_ids for c in clusters.lookup_rule_other_label] == [sorted((bare, kind), key=str)]
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == sorted((bare, first, second), key=str)


def _kind_note(a: UUID, b: UUID, dropped: str = ": A Novel") -> str:
    first, second = sorted((a, b), key=str)
    return (
        f"{first} + {second} are one title to the lookup only without {dropped!r} (without_kind_label), which this "
        "tool does not merge on: check that the label does not name another book (a collection, a memoir)"
    )


def _unjudged_label(a: UUID, b: UUID, dropped: str = ": A Novel") -> str:
    first, second = sorted((a, b), key=str)
    return (
        f"{first} + {second} are joined by a feed row from ['deep_pass_redirect'] only, and their titles are one "
        f"title only without {dropped!r} (without_kind_label): the label can name another book and no operator "
        "has judged it; an operator-promoted pair (--promote-pair) is what merges them"
    )


@pytest.mark.parametrize("sources", [["operator"], ["deep_pass_redirect", "operator"]])
def test_a_kind_label_pair_an_operator_promoted_is_merged_on_the_feed_and_says_so(sources):
    """The tool never merges the pair on the lookup's word. An operator's promotion is a
    person's judgement of these two works: the cluster is a works_detected_duplicates one, and
    a NOTE tells the reviewer which label the two titles differ by. The survivor's title is
    kept (a kind label is no series label to take over). A redirect row that the operator
    then promoted is the operator's."""
    bare, kind = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (kind, "Glass Orchard: A Novel", "Mara Ellison")]

    clusters = _plan(rows, feed={(bare, kind): sources}, tropes={bare: 3})

    (cluster,) = applyable_works_merge_clusters(clusters)
    assert cluster.class_name == "works_detected_duplicates"
    assert cluster.work_ids == sorted((bare, kind), key=str) and cluster.survivor_id == bare
    assert cluster.conflicts == [] and clusters.conflict_blocked == []
    assert db_.survivor_title_plan(cluster) == ("Glass Orchard", None)
    assert cluster.notes == [_kind_note(bare, kind)]
    assert f"    NOTE: {cluster.notes[0]}" in render_works_merge_apply_report(clusters, []).splitlines()
    # Still listed in its own section.
    assert [c.work_ids for c in clusters.lookup_rule_other_label] == [sorted((bare, kind), key=str)]


@pytest.mark.parametrize("enriched", ["bare", "kind"])
def test_a_redirect_row_alone_does_not_make_a_kind_label_pair_applyable(enriched):
    """A redirect row is written when persist's exact title-and-author match lands on another
    row: the two titles were the same string then. Titles that now differ by a kind-of-book
    label were changed since, and nobody judged whether "X: A Novel" is "X" or another book
    ("X: Stories"). The cluster used to be applied as works_detected_duplicates. It is blocked
    like a redirect row inside a conflict, whichever copy would survive, and nothing of it is
    tokenised."""
    bare, kind = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (kind, "Glass Orchard: A Novel", "Mara Ellison")]

    clusters = _plan(rows, feed={(kind, bare): [REDIRECT]}, tropes={{"bare": bare, "kind": kind}[enriched]: 3})

    assert applyable_works_merge_clusters(clusters) == []
    assert clusters.detected_duplicates == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.class_name == "works_conflict_blocked"
    assert blocked.work_ids == sorted((bare, kind), key=str)
    assert blocked.conflicts == [_unjudged_label(bare, kind)]
    assert blocked.notes == [_kind_note(bare, kind)]
    assert len(blocked.reasons) == 1 and "works_detected_duplicates" in blocked.reasons[0]
    lines = db_.cluster_lines(blocked)
    assert f"    CONFLICT: {blocked.conflicts[0]}" in lines
    assert not any("<- survivor" in line for line in lines)
    summary = clusters.summary()
    assert (summary["works_conflict_blocked"], summary["works_detected_duplicates"]) == (1, 0)
    # Still listed in its own section, and never hidden by the block.
    assert [c.work_ids for c in clusters.lookup_rule_other_label] == [sorted((bare, kind), key=str)]
    assert "[works_merge] 0" in render_works_merge_apply_report(clusters, [])


def test_a_redirect_row_on_a_kind_label_pair_blocks_the_cluster_it_would_have_grown():
    """The bare title and its series-labelled copy are an applyable pair by themselves. A
    redirect row to the ": A Novel" copy joins all three; the whole cluster waits for the
    operator, as a cluster that holds any other unjudged pair does."""
    bare, kind, labelled = _ids(3)
    titles = {bare: "Glass Orchard", kind: "Glass Orchard: A Novel", labelled: "Glass Orchard (The Tidewrights, #1)"}
    rows = [(wid, title, "Mara Ellison") for wid, title in titles.items()]

    clusters = _plan(rows, feed={(bare, kind): [REDIRECT]})

    assert applyable_works_merge_clusters(clusters) == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.work_ids == sorted((bare, kind, labelled), key=str)
    assert blocked.conflicts == [_unjudged_label(bare, kind)]

    promoted = _plan(rows, feed={(bare, kind): [REDIRECT, OPERATOR]})
    (cluster,) = applyable_works_merge_clusters(promoted)
    assert cluster.work_ids == sorted((bare, kind, labelled), key=str)
    assert promoted.conflict_blocked == []


def test_a_redirect_row_blocks_a_kind_label_pair_under_a_series_label_and_across_author_rows():
    """The block is decided on the two titles, as the lookup's title rule reads them: the
    label may stand in front of a series label, and the pair need not share an author's
    spelling (then the lookup lists no pair, and the feed row is all there is)."""
    bare, kind = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (kind, "Glass Orchard: A Novel (Vale, #1)", "Tobin Marsh")]
    assert lookup_rule_pairs(rows).matches == {}

    clusters = _plan(rows, feed={(bare, kind): [REDIRECT]})

    assert applyable_works_merge_clusters(clusters) == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.conflicts == [_unjudged_label(bare, kind, ": A Novel (Vale, #1)")]


@pytest.mark.parametrize(
    ("title_a", "title_b"),
    [
        ("Glass Orchard", "Glass Orchard"),
        ("Glass Orchard", "the glass orchard!"),
        ("Glass Orchard", "Glass Orchard (The Tidewrights, #1)"),
        # Two titles the rule does not pair at all: a redirect row is the only evidence, as before.
        ("Glass Orchard", "Glass Orchard: Secret History"),
    ],
)
def test_a_redirect_row_on_any_other_pair_is_applied_as_before(title_a, title_b):
    """Only the kind-label pair changed. A redirect row between two works with the same title,
    or a title and its series-labelled copy, still merges them, filed under the strongest
    class that joined them and with both classes stated."""
    a, b = _ids(2)
    rows = [(a, title_a, "Mara Ellison"), (b, title_b, "Mara Ellison")]
    lookup_pair = bool(lookup_rule_pairs(rows).applyable)

    clusters = _plan(rows, feed={(a, b): [REDIRECT]})

    (cluster,) = applyable_works_merge_clusters(clusters)
    assert cluster.work_ids == [a, b]
    assert cluster.conflicts == [] and clusters.conflict_blocked == []
    assert cluster.class_name == ("works_lookup_rule" if lookup_pair else "works_detected_duplicates")
    assert cluster.evidence_classes == (["works_lookup_rule", FEED] if lookup_pair else [FEED])


@pytest.mark.parametrize(
    ("through", "expected_class", "mixed"),
    [
        # The row joins the ": A Novel" copy to the SERIES-LABELLED copy, which the bare one pairs with.
        ("Glass Orchard (The Tidewrights, #1)", "works_lookup_rule", True),
        # Two rows, each to a third work with another title altogether.
        ("Wholly Other", "works_detected_duplicates", False),
    ],
)
def test_known_residual_a_kind_label_pair_joined_through_a_third_work_is_still_applyable(
    through, expected_class, mixed
):
    """KNOWN RESIDUAL, pinned so that a change to it is a decision. The block is for a feed row
    DIRECTLY between the two works of a kind-label pair. "Glass Orchard" and "Glass Orchard: A
    Novel" joined through a third work, by redirect rows no operator promoted, are one
    applyable cluster: neither row's own two titles are a kind-label pair (the rule does not
    pair them at all), so no row is judged stale. It was so before the block and the plan
    shows it: how each pair was joined, and the NOTE naming the label the two differ by. Only
    the reader of the report stands between this cluster and a merge."""
    bare, third, kind = _ids(3)
    titles = {bare: "Glass Orchard", third: through, kind: "Glass Orchard: A Novel"}
    rows = [(wid, title, "Mara Ellison") for wid, title in titles.items()]
    assert two_phase.title_match(through, "Glass Orchard: A Novel") is None
    feed = {(third, kind): [REDIRECT]} if mixed else {(bare, third): [REDIRECT], (third, kind): [REDIRECT]}

    clusters = _plan(rows, feed=feed, tropes={third: 3})

    (cluster,) = applyable_works_merge_clusters(clusters)
    assert cluster.work_ids == sorted((bare, third, kind), key=str) and cluster.survivor_id == third
    assert cluster.class_name == expected_class
    assert cluster.conflicts == [] and clusters.conflict_blocked == []
    assert cluster.notes == [_kind_note(bare, kind)]
    lines = db_.cluster_lines(cluster)
    assert ("    MIXED EVIDENCE: works_lookup_rule + works_detected_duplicates" in lines) is mixed
    assert f"    NOTE: {_kind_note(bare, kind)}" in lines
    assert sum(line.endswith(": works_detected_duplicates") for line in lines if line.startswith("    why: ")) == len(
        feed
    )
    assert not any(line.startswith("    CONFLICT: ") for line in lines)
    # The pair itself is still listed, report-only, in its own section.
    assert [c.work_ids for c in clusters.lookup_rule_other_label] == [sorted((bare, kind), key=str)]


@pytest.mark.parametrize("sources", [["operator"], ["deep_pass_redirect"]])
def test_a_kind_label_in_front_of_a_series_label_is_explained_once_and_truly(sources):
    """PR #306 review, finding 1: for "Glass Orchard" beside "Glass Orchard: A Novel (Vale,
    #1)" one NOTE said the two "are not a pair by the lookup's rule (another author or another
    title)" and the next that they "are one title to the lookup only without ': A Novel (Vale,
    #1)'". The first was false: they are a pair by the rule, by its kind-label part. One note
    gives that reason and says what it costs: the series label is not taken."""
    bare, labelled = _ids(2)
    long_title = "Glass Orchard: A Novel (Vale, #1)"
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (labelled, long_title, "Mara Ellison")]

    clusters = _plan(rows, feed={(bare, labelled): sources}, tropes={bare: 3})

    (cluster,) = [*applyable_works_merge_clusters(clusters), *clusters.conflict_blocked]
    assert cluster.survivor_id == bare
    assert db_.survivor_title_plan(cluster) == ("Glass Orchard", None)
    assert cluster.notes == [
        _kind_note(bare, labelled, ": A Novel (Vale, #1)")
        + f"; the survivor keeps its title 'Glass Orchard', so the series label of {long_title!r} is not taken"
    ]
    assert not any("not a pair by the lookup's rule" in line for line in db_.cluster_lines(cluster))


def test_a_labelled_survivor_of_a_kind_label_pair_says_nothing_about_a_label_not_taken():
    bare, labelled = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (labelled, "Glass Orchard: A Novel (Vale, #1)", "Mara Ellison")]

    (cluster,) = applyable_works_merge_clusters(_plan(rows, feed={(bare, labelled): [OPERATOR]}, tropes={labelled: 3}))

    assert cluster.survivor_id == labelled
    assert cluster.notes == [_kind_note(bare, labelled, ": A Novel (Vale, #1)")]


def test_a_series_label_pair_gets_no_such_note():
    bare, labelled = _ids(2)
    rows = [(bare, "Glass Orchard", "Mara Ellison"), (labelled, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison")]

    (cluster,) = applyable_works_merge_clusters(_plan(rows))

    assert cluster.notes == []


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
        "works_same_series_position": 0,
        "works_fuzzy_report_only": 0,
        "ignored_self_detections": 0,
    }


# --- a conflict is never hidden, and never merged through another class (PR #303 review) --------

BARE, VOLUME_ONE, VOLUME_TWO = "Hollow Tide", "Hollow Tide (Marrow Coast, #1)", "Hollow Tide (Marrow Coast, #2)"
OPERATOR, REDIRECT = "operator", "deep_pass_redirect"


def _plan(rows, *, tropes=None, feed=None, identity=(), isbn=(), fuzzy=()):
    """Clusters as `plan_works_merge` assembles them, from (work id, title, author) rows.
    `feed` maps a pair of work ids to the sources of its detected_duplicates rows."""
    found = lookup_rule_pairs(rows)
    titles = {work_id: title for work_id, title, _author in rows}
    feed_sources = {frozenset(pair): list(sources) for pair, sources in (feed or {}).items()}
    return plan_works_merge_clusters(
        same_isbn_pairs=list(isbn),
        same_identity_pairs=list(identity),
        detected_duplicate_pairs=[tuple(pair) for pair in feed_sources],
        fuzzy_pairs=list(fuzzy),
        lookup_rule_pairs=found.applyable,
        lookup_conflicts=found.conflict_groups,
        lookup_other_label_pairs=found.other_label,
        lookup_matches=found.matches,
        feed_sources=feed_sources,
        pair_details={LOOKUP: found.details, CONFLICT: found.details, "works_lookup_rule_other_label": found.details},
        stats_by_work={
            work_id: _stats(work_id, title, trope_links=(tropes or {}).get(work_id, 0))
            for work_id, title in titles.items()
        },
    )


def _hollow_tide(author: str = "Mara Ellison"):
    """A bare title beside two volumes of it, one author: the lookup's conflict group."""
    bare, first, second = _ids(3)
    return (bare, first, second), [(bare, BARE, author), (first, VOLUME_ONE, author), (second, VOLUME_TWO, author)]


def _different_books(first, second) -> str:
    return f"{first} and {second} are two different books by the lookup's rule: {VOLUME_ONE!r} / {VOLUME_TWO!r}"


def test_the_lookup_gives_a_conflict_group_its_members_its_pairs_and_the_two_different_books():
    (bare, first, second), rows = _hollow_tide()
    found = lookup_rule_pairs(rows)

    (group,) = found.conflict_groups
    assert group.work_ids == [bare, first, second]
    assert _pairs(group.pairs) == {frozenset((bare, first)), frozenset((bare, second))}
    assert group.different_books == [(first, second)]
    assert found.applyable == []
    assert _pairs(found.conflicts) == _pairs(group.pairs)
    assert {pair: match.kind for pair, match in found.matches.items()} == {
        frozenset((bare, first)): two_phase.WITHOUT_SERIES_LABEL,
        frozenset((bare, second)): two_phase.WITHOUT_SERIES_LABEL,
    }


@pytest.mark.parametrize("enriched", ["bare", "second"])
def test_a_redirect_row_inside_a_conflict_resolves_nothing(enriched):
    """PR #303 review. First probed case: with a redirect row (volume two -> the bare copy) the
    conflict was listed as {bare, volume one} with one `why:` line, a clean pair to the reader,
    and the feed pair merged. A redirect row is written when persist's exact title-and-author
    match lands on another row: it carries no judgement about which volume the bare copy is,
    and inside a conflict it can only be stale. The conflict is listed whole and the pair is
    not applied, whichever copy would survive."""
    (bare, first, second), rows = _hollow_tide()
    clusters = _plan(rows, feed={(second, bare): [REDIRECT]}, tropes={{"bare": bare, "second": second}[enriched]: 3})

    assert applyable_works_merge_clusters(clusters) == []
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == [bare, first, second]
    assert len(conflict.reasons) == 2 and all("works_lookup_rule_conflict (" in r for r in conflict.reasons)
    assert conflict.conflicts == [_different_books(first, second)]
    (blocked,) = clusters.conflict_blocked
    assert blocked.work_ids == sorted((bare, second), key=str)
    assert blocked.conflicts == [
        f"{bare} + {second} are joined inside a works_lookup_rule_conflict group by a feed row from "
        f"['deep_pass_redirect'] only: an operator-promoted pair (--promote-pair) is what resolves a conflict"
    ]


@pytest.mark.parametrize("sources", [[OPERATOR], [REDIRECT, OPERATOR]])
def test_an_operator_promoted_pair_resolves_a_conflict(sources):
    """--promote-pair is the operator saying which volume the bare copy is. The pair is
    applyable, says where it stands, and the conflict is still listed whole."""
    (bare, first, second), rows = _hollow_tide()
    clusters = _plan(rows, feed={(bare, first): sources}, tropes={bare: 3})

    (promoted,) = applyable_works_merge_clusters(clusters)
    assert promoted.class_name == FEED and promoted.work_ids == sorted((bare, first), key=str)
    assert promoted.conflicts == []
    assert sum("works_lookup_rule_conflict" in note for note in promoted.notes) == 2
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == [bare, first, second]


@pytest.mark.parametrize("joined_by", ["feed", "identity", "isbn"])
@pytest.mark.parametrize("enriched", ["bare", "first"])
def test_a_cluster_that_holds_two_different_volumes_is_not_applyable_whatever_joined_it(joined_by, enriched):
    """PR #303 review, second probed case: feed rows (bare, volume one) and (bare, volume
    two) merged all three works, and the conflict section was empty. Operator rows too: two
    promotions cannot both be right."""
    (bare, first, second), rows = _hollow_tide()
    pairs = [(bare, first), (second, bare)]
    joined = {
        "feed": {"feed": {pair: [OPERATOR] for pair in pairs}},
        "identity": {"identity": pairs},
        "isbn": {"isbn": pairs},
    }
    clusters = _plan(rows, tropes={{"bare": bare, "first": first}[enriched]: 3}, **joined[joined_by])

    assert applyable_works_merge_clusters(clusters) == []
    assert clusters.detected_duplicates == clusters.same_identity == clusters.same_isbn == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.class_name == "works_conflict_blocked"
    assert blocked.work_ids == [bare, first, second]
    assert len(blocked.reasons) == 2  # how it was joined is still stated
    assert blocked.conflicts == [_different_books(first, second)]
    assert not any("<- survivor" in line for line in db_.cluster_lines(blocked))
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.work_ids == [bare, first, second]
    assert clusters.summary()["works_conflict_blocked"] == 1


def test_a_blocked_cluster_does_not_hide_another_report_only_pair_of_its_works():
    """Report-only pairs are dropped only when their works are MERGING together; a blocked
    cluster merges nothing."""
    (bare, first, second), rows = _hollow_tide()
    clusters = _plan(rows, feed={(bare, first): [OPERATOR], (bare, second): [OPERATOR]}, fuzzy=[(first, second)])

    assert [c.work_ids for c in clusters.fuzzy_report_only] == [sorted((first, second), key=str)]


def test_a_conflict_cannot_grow_an_applyable_cluster():
    (bare, first, second), rows = _hollow_tide()
    a, b = _ids(2)
    rows += [(a, "Glass Orchard", "Mara Ellison"), (b, "Glass Orchard (The Tidewrights, #1)", "Mara Ellison")]
    clusters = _plan(rows, identity=[(a, bare)])

    assert {wid for c in applyable_works_merge_clusters(clusters) for wid in c.work_ids} == {a, b, bare}
    (conflict,) = clusters.lookup_rule_conflict
    assert conflict.class_name == "works_lookup_rule_conflict"
    assert set(conflict.work_ids) == {bare, first, second}
    assert clusters.summary()["works_lookup_rule_conflict"] == 1


# --- two labels of one title in one cluster (PR #303 review, final round) ------------------------


@pytest.mark.parametrize("enriched", ["bare", "first", "second"])
def test_two_volumes_joined_through_a_bare_copy_are_blocked_whichever_copy_survives(enriched):
    """The bare copy is credited "Jamie Carrow", the volumes "Jamie S. A. Carrow": no lookup
    pair, so no lookup conflict, and two feed rows join all three. The block used to be decided
    from the survivor's title: with the bare copy best enriched it held, with volume one best
    enriched all three merged and volume two's reads moved onto volume one, with no CONFLICT
    and no NOTE. It is decided on the cluster's titles."""
    bare, first, second = _ids(3)
    rows = [
        (bare, BARE, "Jamie Carrow"),
        (first, VOLUME_ONE, "Jamie S. A. Carrow"),
        (second, VOLUME_TWO, "Jamie S. A. Carrow"),
    ]
    assert lookup_rule_pairs(rows).conflict_groups == []
    clusters = _plan(
        rows,
        feed={(bare, first): [OPERATOR], (bare, second): [OPERATOR]},
        tropes={{"bare": bare, "first": first, "second": second}[enriched]: 5},
    )

    assert applyable_works_merge_clusters(clusters) == []
    (blocked,) = clusters.conflict_blocked
    assert blocked.work_ids == [bare, first, second]
    assert blocked.conflicts == [
        f"{first} and {second} carry different series labels of one title: {VOLUME_ONE!r} / {VOLUME_TWO!r}"
    ]


@pytest.mark.parametrize(
    ("sources", "applyable"), [([OPERATOR], True), ([REDIRECT, OPERATOR], True), ([REDIRECT], False)]
)
def test_one_book_stored_under_two_label_spellings_merges_only_as_an_operator_promoted_pair(sources, applyable):
    """ "X (Marrow Coast, #1)" and "X (The Marrow Coast Saga, #1)": two label spellings of one
    book, or two books. Only the operator can say; a two-work cluster that is itself an
    operator-promoted pair is the one exemption."""
    one, other = _ids(2)
    spelled = "Hollow Tide (The Marrow Coast Saga, #1)"
    rows = [(one, VOLUME_ONE, "Mara Ellison"), (other, spelled, "Mara Ellison")]
    clusters = _plan(rows, feed={(one, other): sources})

    assert [c.work_ids for c in applyable_works_merge_clusters(clusters)] == ([[one, other]] if applyable else [])
    assert [c.conflicts for c in clusters.conflict_blocked] == (
        []
        if applyable
        else [[f"{one} and {other} carry different series labels of one title: {VOLUME_ONE!r} / {spelled!r}"]]
    )


def test_an_operator_pair_does_not_exempt_a_cluster_of_three():
    one, other, third = _ids(3)
    spelled = "Hollow Tide (The Marrow Coast Saga, #1)"
    rows = [(one, VOLUME_ONE, "Mara Ellison"), (other, spelled, "Mara Ellison"), (third, VOLUME_ONE, "Mara Ellison")]
    clusters = _plan(rows, feed={(one, other): [OPERATOR]})  # `one` and `third` are a same-title lookup pair

    assert applyable_works_merge_clusters(clusters) == []
    assert len(clusters.conflict_blocked) == 1


# --- the survivor takes the series label of its own pair (PR #303 review) -----------------------


def _survivor_plan(rows, **given):
    """The one applyable cluster of `rows` and its title plan."""
    (cluster,) = applyable_works_merge_clusters(_plan(rows, **given))
    return cluster, db_.survivor_title_plan(cluster)


@pytest.mark.parametrize(
    ("survivor_title", "loser_title", "new_title"),
    [
        (BARE, VOLUME_ONE, VOLUME_ONE),
        # PR #303 review, final round: the loser's whole string was taken, so the survivor
        # lost its own article, accent or symbol to the loser's spelling. The survivor keeps
        # its own title and gains the label.
        ("The Stand", "Stand (Castle Rock, #1)", "The Stand (Castle Rock, #1)"),
        ("Les Misérables", "Les Miserables (Classics, #3)", "Les Misérables (Classics, #3)"),
        ("C++ Primer", "C Primer (Lippman, #1)", "C++ Primer (Lippman, #1)"),
        ("hollow  tide", "Hollow Tide  (Marrow Coast, #2).", "hollow  tide (Marrow Coast, #2)"),
    ],
)
def test_a_survivor_with_no_series_label_takes_the_label_of_its_own_pair(survivor_title, loser_title, new_title):
    """PR #303 review: the merge kept the survivor's bare title and deleted the labelled one,
    the only record of the series until GH #300. With the label gone, the next dry run offered
    the bare survivor and the OTHER volume as a clean pair."""
    survivor, loser = _ids(2)
    rows = [(survivor, survivor_title, "Mara Ellison"), (loser, loser_title, "Mara Ellison")]

    cluster, plan = _survivor_plan(rows, tropes={survivor: 3})

    assert cluster.survivor_id == survivor
    assert plan == (survivor_title, new_title)
    comp = WorkMergeComposition(
        cluster=cluster, survivor_id=survivor, loser_ids=[loser], survivor_title=survivor_title, retitle=new_title
    )
    assert works_merge_tokens([comp]) >= {f"retitle_survivor:{(survivor, survivor_title, new_title)}"}
    assert not any(token.startswith("keep_title:") for token in works_merge_tokens([comp]))
    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])
    assert f"    survivor takes title {new_title!r} (was {survivor_title!r})" in report.splitlines()


@pytest.mark.parametrize(
    ("survivor_title", "loser_title"),
    [(VOLUME_ONE, BARE), (BARE, "hollow tide"), (BARE, "The Hollow Tide")],
)
def test_a_survivor_keeps_its_title_when_it_has_a_label_or_no_loser_has_one(survivor_title, loser_title):
    survivor, loser = _ids(2)
    rows = [(survivor, survivor_title, "Mara Ellison"), (loser, loser_title, "Mara Ellison")]

    cluster, plan = _survivor_plan(rows, tropes={survivor: 3})

    assert plan == (survivor_title, None)
    assert cluster.notes == []
    comp = WorkMergeComposition(cluster=cluster, survivor_id=survivor, loser_ids=[], survivor_title=survivor_title)
    assert works_merge_tokens([comp]) >= {f"keep_title:{(survivor, survivor_title)}"}
    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])
    assert f"    survivor keeps title {survivor_title!r}" in report.splitlines()


def test_a_survivor_does_not_take_the_series_title_of_another_authors_book():
    """PR #303 review, final round: "Hollow Tide" by Ali Smith (the survivor) is joined by
    works_same_identity to "Hollow Tide" by Zadie Smith (the word "Smith" in common), which the
    lookup's rule pairs with her "Hollow Tide (Marrow Coast, #1)". Ali Smith's row was planned
    to take Zadie Smith's series title: the retitle looked at titles only."""
    hers, theirs, labelled = _ids(3)
    rows = [(hers, BARE, "Ali Smith"), (theirs, BARE, "Zadie Smith"), (labelled, VOLUME_ONE, "Zadie Smith")]

    cluster, plan = _survivor_plan(rows, identity=[(hers, theirs)], tropes={hers: 5})

    assert cluster.survivor_id == hers and cluster.work_ids == [hers, theirs, labelled]
    assert plan == (BARE, None)
    assert cluster.notes == [
        f"the survivor keeps its title {BARE!r}: {VOLUME_ONE!r} carries a series label, but that work and the "
        "survivor are not a pair by the lookup's rule (another author or another title), so the label is not taken"
    ]


def test_a_feed_pair_across_authors_is_not_retitled():
    survivor, loser = _ids(2)
    rows = [(survivor, BARE, "Ali Smith"), (loser, VOLUME_ONE, "Zadie Smith")]

    cluster, plan = _survivor_plan(rows, feed={(survivor, loser): [OPERATOR]}, tropes={survivor: 5})

    assert plan == (BARE, None)
    assert len(cluster.notes) == 1 and "the label is not taken" in cluster.notes[0]


def test_a_hand_built_cluster_with_no_lookup_evidence_keeps_its_title():
    """`compose_cluster_merge` on a cluster nobody planned (the composition tests build them)."""
    survivor, loser = _ids(2)
    cluster = WorksMergeCluster(
        class_name=FEED, work_ids=[survivor, loser], titles=[BARE, VOLUME_ONE], survivor_id=survivor
    )

    assert db_.survivor_title_plan(cluster) == (BARE, None)


@pytest.mark.parametrize(
    ("reviewed", "fresh"),
    [
        ((BARE, VOLUME_ONE), (BARE, VOLUME_TWO)),  # the loser's label changed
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


def test_after_the_first_merge_the_other_volume_is_still_not_a_pair_of_the_survivor():
    """The two rounds of the review's sequence, on the pure functions. Round one: the operator
    promotes (bare, volume one) out of the conflict and the bare copy survives. Round two is
    planned from what round one leaves."""
    (bare, first, second), rows = _hollow_tide()
    promoted, (kept_title, new_title) = _survivor_plan(rows, feed={(bare, first): [OPERATOR]}, tropes={bare: 5})
    assert promoted.survivor_id == bare
    assert (kept_title, new_title) == (BARE, VOLUME_ONE)

    round_two = lookup_rule_pairs([(bare, new_title, "Mara Ellison"), (second, VOLUME_TWO, "Mara Ellison")])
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
    assert not any("disagree on the first-publication year" in line for line in lines)  # one year known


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
    survivor, loser = _ids(2)
    (cluster,) = applyable_works_merge_clusters(
        _plan([(survivor, "Glass Orchard", "Mara Ellison"), (loser, labelled, "Mara Ellison")], tropes={survivor: 3})
    )

    expected = [f"the series position in {labelled!r} is not a single whole number: check these are the same volume"]
    assert cluster.notes == (expected if noted else [])


def test_a_report_only_cluster_is_never_tokenised():
    (_bare, first, second), rows = _hollow_tide()
    clusters = _plan(rows)
    text = render_works_merge_apply_report(clusters, [], db_target=None)

    assert "=== works_lookup_rule_conflict (1)  (NEVER APPLIED — operator triage only) ===" in text
    assert f"    CONFLICT: {first} and {second} are two different books by the lookup's rule: " in text
    assert "[works_merge] 0" in text


# --- the apply writes the title it planned, or nothing (PR #303 review, final round) -----------


class _TitleSession:
    """What `apply_works_merge` asks of a session for a composition with no losers: the
    survivors' titles before the first write, then the survivor's row."""

    def __init__(self, survivor):
        self.survivor = survivor
        self.loaded = []
        self.flushes = 0

    def execute(self, _statement):
        return SimpleNamespace(all=lambda: [(self.survivor.id, self.survivor.title)])

    def get(self, model, _key):
        self.loaded.append(model)
        return self.survivor

    def flush(self):
        self.flushes += 1


def _apply_a_retitle(monkeypatch, tmp_path, *, title_at_apply: str):
    survivor = SimpleNamespace(id=uuid4(), title=title_at_apply)
    cluster = WorksMergeCluster(class_name=LOOKUP, work_ids=[survivor.id], titles=[BARE], survivor_id=survivor.id)
    comp = WorkMergeComposition(
        cluster=cluster, survivor_id=survivor.id, loser_ids=[], survivor_title=BARE, retitle=VOLUME_ONE
    )
    reviewed = db_.write_works_merge_apply_report(WorksMergeClusters(), [comp], reports_dir=tmp_path)
    monkeypatch.setattr(db_, "plan_works_merge", lambda session: WorksMergeClusters(lookup_rule=[cluster]))
    monkeypatch.setattr(db_, "compose_cluster_merge", lambda session, _cluster: comp)
    monkeypatch.setattr(db_.legacy_styles, "refuse_if_referenced", lambda session, **ids: None)
    monkeypatch.setattr(db_.style_tag_merge, "recompute_author_profiles", lambda session, ids: 0)
    session = _TitleSession(survivor)
    return session, survivor, reviewed


def test_the_apply_writes_the_planned_title_onto_the_survivor(monkeypatch, tmp_path):
    session, survivor, reviewed = _apply_a_retitle(monkeypatch, tmp_path, title_at_apply=BARE)

    applied = db_.apply_works_merge(session, reviewed)

    assert survivor.title == VOLUME_ONE
    assert (applied["retitle_survivor"], applied["skipped_stale"]) == (1, 0)


def test_the_apply_refuses_before_any_write_when_the_survivors_title_is_not_the_planned_one(monkeypatch, tmp_path):
    """The stale-title branch. The tokens come from the plan's own reads; the title is read
    again in front of the first write, and a survivor that no longer has the title the plan
    saw refuses the whole apply. It used to count the retitle as skipped AFTER the loser had
    been deleted: the merge done, the label gone."""
    session, survivor, reviewed = _apply_a_retitle(monkeypatch, tmp_path, title_at_apply="Hollow Tides")

    with pytest.raises(db_.WorksMergeStaleTitleError, match="'Hollow Tide'.*'Hollow Tides'") as refused:
        db_.apply_works_merge(session, reviewed)

    assert isinstance(refused.value, ValueError)
    assert "Nothing was changed" in str(refused.value)
    assert survivor.title == "Hollow Tides"
    assert session.loaded == [] and session.flushes == 0


# --- the apply's counts are the plan's -----------------------------------------------------------


def test_the_apply_recomputes_and_counts_each_author_once_as_the_plan_names_them(monkeypatch, tmp_path):
    """Prod, 2026-12-24: the reviewed report held 16 `recompute_author_profile:` tokens and the
    apply printed `recompute_author_profile 23`. The merge was right; the two numbers counted
    different things. A token names an author once, however many clusters list them; the apply
    recomputed, and counted, the author once per cluster.

    Two clusters by one author, the second co-written: three entries in the composition lists,
    two tokens. The apply recomputes each of the two authors once, after the last cluster is
    merged, and prints 2."""
    shared, co_author = _ids(2)
    comps = []
    for authors in ([shared], [shared, co_author]):
        (work,) = _ids(1)
        cluster = WorksMergeCluster(class_name=LOOKUP, work_ids=[work], titles=[BARE], survivor_id=work)
        comps.append(
            WorkMergeComposition(
                cluster=cluster, survivor_id=work, loser_ids=[], survivor_title=BARE, recompute_author_ids=authors
            )
        )
    reviewed = db_.write_works_merge_apply_report(WorksMergeClusters(), comps, reports_dir=tmp_path)
    report = reviewed.read_text(encoding="utf-8")
    planned = {token for token in db_.parse_works_merge_report(report) if token.startswith("recompute_author_profile:")}
    assert planned == {f"recompute_author_profile:{shared}", f"recompute_author_profile:{co_author}"}
    assert report.count("recompute_author_profiles=[") == 2 and report.count(repr(shared)) == 2  # listed per cluster

    by_survivor = {comp.survivor_id: comp for comp in comps}
    monkeypatch.setattr(
        db_, "plan_works_merge", lambda session: WorksMergeClusters(lookup_rule=[comp.cluster for comp in comps])
    )
    monkeypatch.setattr(db_, "compose_cluster_merge", lambda session, cluster: by_survivor[cluster.survivor_id])
    monkeypatch.setattr(db_.legacy_styles, "refuse_if_referenced", lambda session, **ids: None)
    session = _TitleSession(SimpleNamespace(id=comps[0].survivor_id, title=BARE))
    recomputed = []

    def _recompute(_session, author_ids):
        """As `style_tag_merge.recompute_author_profiles`: each author given, once."""
        distinct = sorted(set(author_ids), key=str)
        recomputed.append((distinct, session.flushes))
        return len(distinct)

    monkeypatch.setattr(db_.style_tag_merge, "recompute_author_profiles", _recompute)

    applied = db_.apply_works_merge(session, reviewed)

    assert applied["recompute_author_profile"] == len(planned) == 2
    assert applied["skipped_stale"] == 0
    # One pass over the distinct authors, with every cluster's writes already flushed.
    assert recomputed == [(sorted((shared, co_author), key=str), session.flushes)]
    assert session.flushes > 0


def test_a_cluster_skipped_as_stale_leaves_its_authors_alone(monkeypatch, tmp_path):
    """A survivor that vanished between the fresh plan and its turn is counted stale and
    nothing of its cluster is applied; that holds for its authors' profiles too."""
    (work, author) = _ids(2)
    cluster = WorksMergeCluster(class_name=LOOKUP, work_ids=[work], titles=[BARE], survivor_id=work)
    comp = WorkMergeComposition(
        cluster=cluster, survivor_id=work, loser_ids=[], survivor_title=BARE, recompute_author_ids=[author]
    )
    reviewed = db_.write_works_merge_apply_report(WorksMergeClusters(), [comp], reports_dir=tmp_path)
    monkeypatch.setattr(db_, "plan_works_merge", lambda session: WorksMergeClusters(lookup_rule=[cluster]))
    monkeypatch.setattr(db_, "compose_cluster_merge", lambda session, _cluster: comp)
    monkeypatch.setattr(db_.legacy_styles, "refuse_if_referenced", lambda session, **ids: None)
    asked = []
    monkeypatch.setattr(
        db_.style_tag_merge,
        "recompute_author_profiles",
        lambda session, ids: asked.append(sorted(set(ids), key=str)) or len(set(ids)),
    )

    applied = db_.apply_works_merge(_TitleSession(None), reviewed)

    assert (applied["skipped_stale"], applied["recompute_author_profile"]) == (1, 0)
    assert [ids for ids in asked if ids] == []


# --- a report from before the redirect-row block (same token version, v2) -----------------------


class _RecordingSession:
    """A session for an apply whose only composition has no losers: it answers for the works
    it holds and records every row asked of it. It has no `delete`, `add` or `query`: an apply
    that reached for a loser would fail here."""

    def __init__(self, *works):
        self.works = {work.id: work for work in works}
        self.asked: list[tuple[object, object]] = []
        self.flushes = 0

    def execute(self, _statement):
        return SimpleNamespace(all=lambda: [(work.id, work.title) for work in self.works.values()])

    def get(self, model, key):
        self.asked.append((model, key))
        return self.works.get(key)

    def flush(self):
        self.flushes += 1


def test_a_report_from_before_the_redirect_block_applies_without_the_cluster_now_blocked(monkeypatch, tmp_path):
    """The token block did not change version with the block, so a report written by the code
    before it is accepted. Such a report can hold the tokens of a kind-label pair joined by a
    redirect row alone: reviewed then as a works_detected_duplicates merge. This code's fresh
    plan (the real planner, on the same works) files that cluster as blocked and composes
    nothing for it. The gate refuses only tokens the report LACKS, so the apply goes ahead:
    the other reviewed cluster is applied, nothing of the blocked one is read or written, and
    each of its reviewed tokens is counted as skipped_stale."""
    bare, kind, tide, tide_labelled = _ids(4)
    rows = [
        (bare, "Glass Orchard", "Mara Ellison"),
        (kind, "Glass Orchard: A Novel", "Mara Ellison"),
        (tide, BARE, "Mara Ellison"),
        (tide_labelled, VOLUME_ONE, "Mara Ellison"),
    ]
    fresh = _plan(rows, feed={(kind, bare): [REDIRECT]}, tropes={bare: 3, tide: 3})
    (tide_cluster,) = applyable_works_merge_clusters(fresh)
    (blocked,) = fresh.conflict_blocked
    assert tide_cluster.work_ids == sorted((tide, tide_labelled), key=str) and tide_cluster.survivor_id == tide
    assert blocked.work_ids == sorted((bare, kind), key=str)

    # What the code before the block planned for the pair, as its report held it.
    was_planned = WorkMergeComposition(
        cluster=WorksMergeCluster(class_name=FEED, work_ids=blocked.work_ids, titles=blocked.titles, survivor_id=bare),
        survivor_id=bare,
        loser_ids=[kind],
        drop_contributors=[(kind, uuid4(), "Author")],
        delete_detection_pairs=[(kind, bare)],
        delete_work_ids=[kind],
        survivor_title="Glass Orchard",
    )
    # The other cluster, kept to a retitle so that the session needs no loser rows.
    still_planned = WorkMergeComposition(
        cluster=tide_cluster, survivor_id=tide, loser_ids=[], survivor_title=BARE, retitle=VOLUME_ONE
    )
    reviewed = db_.write_works_merge_apply_report(
        WorksMergeClusters(), [was_planned, still_planned], reports_dir=tmp_path
    )
    stale_tokens = works_merge_tokens([was_planned])
    assert stale_tokens == {
        f"merge_cluster:{bare}:{[str(kind)]}",
        f"drop_contributor:{was_planned.drop_contributors[0]}",
        f"delete_detection:{(kind, bare)}",
        f"delete_work:{kind}",
        f"keep_title:{(bare, 'Glass Orchard')}",
    }
    assert stale_tokens < db_.parse_works_merge_report(reviewed.read_text(encoding="utf-8"))

    def _compose(_session, cluster):
        assert cluster is tide_cluster, "a blocked cluster was composed"
        return still_planned

    monkeypatch.setattr(db_, "plan_works_merge", lambda session: fresh)
    monkeypatch.setattr(db_, "compose_cluster_merge", _compose)
    monkeypatch.setattr(db_.legacy_styles, "refuse_if_referenced", lambda session, **ids: None)
    survivor = SimpleNamespace(id=tide, title=BARE)
    session = _RecordingSession(survivor)

    applied = db_.apply_works_merge(session, reviewed)

    assert survivor.title == VOLUME_ONE
    assert applied == {
        **dict.fromkeys(applied, 0),
        "retitle_survivor": 1,
        "skipped_stale": len(stale_tokens),
    }
    assert len(stale_tokens) == 5
    # Only the applied cluster's survivor was asked for: no row of the blocked pair.
    assert [key for _model, key in session.asked] == [tide]
    assert list(tmp_path.glob("works-merge-*.txt")) == [reviewed]  # no drift report was written


# --- what the merge costs in pitch reasons (PR #303 review, final round) -----------------------


CHRONICLE = "Hollow Tide: The Marrow Coast Chronicle"
STALE_LINE = "    pitch reasons (because_title) naming a title the surviving work's title will not match: "
STALE_HEDGE = (
    "(an estimate of how many stop showing, not a bound: counted by title across all readers, and only for this "
    "cluster's titles)"
)


def _cluster_titled(*titles: str) -> WorksMergeCluster:
    ids = _ids(len(titles))
    return WorksMergeCluster(class_name=LOOKUP, work_ids=ids, titles=list(titles), survivor_id=ids[0])


def test_only_a_title_the_surviving_title_does_not_match_leaves_a_reason_without_its_book():
    """GH #285, after the read side changed (`pitches.history_titles`): a pitch's reason is
    matched to the reader's history by the lookup's title rule. A reason naming the bare title
    still shows when the survivor ends as the labelled one, so it is not a cost of the merge.
    The first version of this count (PR #303) compared titles by case and whitespace and
    counted every bare/labelled merge's reasons as lost."""
    cluster = _cluster_titled(BARE, VOLUME_ONE, "hollow tide", VOLUME_TWO, "Hollow Tide: A Novel", CHRONICLE)

    # The survivor ends as volume one: the bare spellings match it; another volume, a kind
    # label beside a series label and a subtitle do not.
    assert db_.titles_leaving(cluster, VOLUME_ONE) == [VOLUME_TWO, "Hollow Tide: A Novel", CHRONICLE]
    # The survivor ends bare: every labelled copy matches it; only the subtitle is another title.
    assert db_.titles_leaving(cluster, BARE) == [CHRONICLE]


def test_a_bare_and_labelled_pair_costs_no_pitch_reason_either_way():
    cluster = _cluster_titled(BARE, VOLUME_ONE)

    assert db_.titles_leaving(cluster, VOLUME_ONE) == []
    assert db_.titles_leaving(cluster, BARE) == []


def test_a_leaving_title_is_decided_by_the_function_the_read_side_matches_with(monkeypatch):
    """One rule: were the read side's rule to change, this count follows it."""
    cluster = _cluster_titled(BARE, VOLUME_ONE, CHRONICLE)

    monkeypatch.setattr(two_phase, "title_match", lambda *_titles: None)
    assert db_.titles_leaving(cluster, VOLUME_ONE) == [BARE, CHRONICLE]  # the final title itself never leaves
    monkeypatch.setattr(two_phase, "title_match", lambda *_titles: object())
    assert db_.titles_leaving(cluster, VOLUME_ONE) == []


def test_the_composition_counts_reasons_for_the_leaving_titles_only():
    """No leaving title, no query; otherwise the one count statement over exactly those titles."""
    from agentic_librarian.etl import dedup_backfill

    seen = []

    class _Counting:
        def execute(self, statement):
            seen.append(statement)
            return SimpleNamespace(scalar=lambda: 3)

    assert dedup_backfill.count_stale_pitch_reasons(_Counting(), _cluster_titled(BARE, VOLUME_ONE), VOLUME_ONE) == 0
    assert seen == []

    cluster = _cluster_titled(BARE, VOLUME_ONE, CHRONICLE)
    assert dedup_backfill.count_stale_pitch_reasons(_Counting(), cluster, VOLUME_ONE) == 3
    (statement,) = seen
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    assert str(compiled).endswith("IN ('hollow tide: the marrow coast chronicle')")


def test_pitch_reasons_are_counted_by_normalised_title_in_one_column_explicit_statement():
    statement = db_.stale_pitch_reasons_select([BARE, "  Hollow   TIDE (Marrow Coast, #1) "])
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})

    assert " ".join(str(compiled).split()) == (
        "SELECT count(*) AS count_1 FROM suggestions "
        r"WHERE trim(regexp_replace(lower(suggestions.because_title), '\\s+', ' ', 'g')) "
        "IN ('hollow tide', 'hollow tide (marrow coast, #1)')"
    )


def test_the_report_and_the_plan_say_how_many_pitch_reasons_a_merge_makes_stale():
    survivor, loser = _ids(2)
    cluster = WorksMergeCluster(
        class_name=LOOKUP, work_ids=[survivor, loser], titles=[BARE, VOLUME_ONE], survivor_id=survivor
    )
    comp = WorkMergeComposition(cluster=cluster, survivor_id=survivor, loser_ids=[loser], stale_pitch_reasons=4)

    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])

    (line,) = [line for line in report.splitlines() if line.startswith(STALE_LINE)]
    # PR #306 review, finding 3: it read "(at most that many stop showing)", a bound the count
    # does not have (a reason that names a title outside the cluster is not counted).
    assert line == f"{STALE_LINE}4 {STALE_HEDGE}"
    assert "at most" not in report and "upper bound" not in report
    assert works_merge_tokens([comp]) == works_merge_tokens(
        [WorkMergeComposition(cluster=cluster, survivor_id=survivor, loser_ids=[loser])]
    )  # display only: never a token
    assert "because_title" in db_.KEPT_FROM_THE_SURVIVOR
    assert "lookup's title rule" in db_.KEPT_FROM_THE_SURVIVOR


def test_a_merge_that_costs_no_pitch_reason_prints_no_line_about_them():
    cluster = _cluster_titled(BARE, VOLUME_ONE)
    comp = WorkMergeComposition(cluster=cluster, survivor_id=cluster.survivor_id, loser_ids=cluster.work_ids[1:])

    report = render_works_merge_apply_report(WorksMergeClusters(), [comp])

    assert not any(line.startswith(STALE_LINE) for line in report.splitlines())
