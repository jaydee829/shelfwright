"""GH #300: the standing file settles (ADR-110), measured directly.

The owner keeps ONE corrections file and passes it to every run. The rule this file tests,
for every scenario: once a file has been applied, the same file (a) is not refused, (b) plans
zero operations, on every later run, and (c) changes nothing a first apply left. Three review
rounds of PR #329 each found a line that changed meaning once a row it named was merged away;
this harness generates the combinations (line kind x how the row is named x whether the
survivor has a Hardcover id x when the merge line is added) instead of probing one at a time.

"Apply" is the plan's own `after` catalog, as in test_series_rulings.py; CI executes the real
apply round trip against Postgres in test_series_rulings_db.py.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field, replace

import pytest

from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.etl.merge_repair import PlanError
from agentic_librarian.series.names import OPERATOR, TITLE_LABEL
from test.unit.test_series_rulings import (
    OTHER_WRITER,
    WRITER,
    answer,
    found,
    link_ruling,
    merge_ruling,
    name_ruling,
    not_a_series,
    raw,
    restore_ruling,
    row,
    sid,
    stored,
    uid,
    work,
)

A_HC, B_HC, C_HC, D_HC = 500, 600, 700, 800


@dataclass(frozen=True)
class File:
    """One version of the standing file, and the recorded answers the run has (none for a
    corrections-only run)."""

    corrections: tuple[sb.Correction, ...] = ()
    rulings: tuple[sb.Ruling, ...] = ()
    answers: tuple[sb.Answer, ...] = ()

    def inputs(self) -> sb.PlanInputs:
        scope = sb.LINKS if self.answers else sb.CORRECTIONS_ONLY
        return sb.PlanInputs(self.answers, self.corrections, scope, self.rulings)


@dataclass
class Scenario:
    name: str
    catalog: sb.Catalog
    phases: list[File]
    # A first plan of a phase's file may be refused (a new line the planner cannot take is
    # refused up front, before anything is applied): the scenario says which phase may.
    may_refuse_at: set[int] = field(default_factory=set)


def _state(catalog: sb.Catalog) -> tuple[dict, dict]:
    rows = {str(r.id): replace(r, author_keys=frozenset(), created_at=None) for r in catalog.series}
    links = {work_id: frozenset(held) for work_id, held in catalog.links.items() if held}
    return rows, links


def settle(scenario: Scenario) -> str | None:
    """Plan and apply each phase in turn; after each, plan the same file twice more. Returns
    None when every applied file settles, else what went wrong (a refusal of an applied file,
    operations on a later run, or a later run that changed the catalog)."""
    catalog = scenario.catalog
    for index, file in enumerate(scenario.phases):
        try:
            first = sb.plan_backfill(catalog, file.inputs())
        except PlanError as error:
            if index in scenario.may_refuse_at:
                return None
            return f"phase {index}: the file is refused before it was ever applied: {error}"
        applied = first.after
        for run in (2, 3):
            try:
                later = sb.plan_backfill(applied, file.inputs())
            except PlanError as error:
                return f"phase {index} run {run}: the applied file is refused: {error}"
            if later.operations():
                return f"phase {index} run {run}: plans {later.operations()}"
            if _state(later.after) != _state(applied):
                return f"phase {index} run {run}: the catalog changed"
        catalog = applied
    return None


# --- the catalog every generated scenario starts from -------------------------------------------------


def _catalog(
    *, a_has_id: bool, b_has_id: bool, w1_in_b: str, dismissed: str | None = None, w4_author: str = WRITER
) -> sb.Catalog:
    """Row A ("Glass Saga", the row merged away) and row B ("Glassy", the row kept), one
    author; row C ("Tide") a third series W1 is also in (at 7), so W1 is in three rows when it
    is in B. W1 is in A at 1. `w1_in_b`: "same" (W1 also in B at 1: one book, one place),
    "other" (in B at 2) or "no". W2 is in A at 3 and W3 in B at 4, so a merge always has a
    link to move and a survivor with a book. `dismissed`: "A" or "B", ruled not a series (its
    links gone). W4, linked nowhere, is by `w4_author`."""
    a = row(1, "Glass Saga", "glass saga", A_HC if a_has_id else None, not_a_series=dismissed == "A")
    b = row(2, "Glassy", "glassy", B_HC if b_has_id else None, not_a_series=dismissed == "B")
    c = row(3, "Tide", "tide", C_HC)
    w1 = [stored(3, 7)]
    if dismissed != "A":
        w1.append(stored(1, 1, source=TITLE_LABEL))
    if dismissed != "B" and w1_in_b == "same":
        w1.append(stored(2, 1))
    elif dismissed != "B" and w1_in_b == "other":
        w1.append(stored(2, 2))
    links = {uid(1): tuple(w1)}
    if dismissed != "A":
        links[uid(2)] = (stored(1, 3),)
    if dismissed != "B":
        links[uid(3)] = (stored(2, 4),)
    works = {uid(n): work(f"Glass Book {n}") for n in (1, 2, 3)}
    works[uid(4)] = work("Glass Book 4", w4_author)
    return sb.Catalog(works, (a, b, c), links)


def _ref(n: int, hardcover: int | None, style: str) -> str:
    return f"hardcover:{hardcover}" if style == "hardcover" and hardcover is not None else sid(n)


LINE_KINDS = ("set_same", "set_other", "remove", "link", "name", "not_a_series", "restore")


def _line(
    kind: str, n: int, ref: str, hardcover: int | None
) -> tuple[tuple[sb.Correction, ...], tuple[sb.Ruling, ...]] | None:
    """The one line about row `n` (1 = A, merged away; 2 = B, kept), as (corrections,
    rulings); None when the line cannot name the row that way (a `link` needs its Hardcover
    id)."""
    name = ("Glass Saga", "Glassy")[n - 1]
    if kind == "set_same":
        return (sb.Correction(sb.SET, uid(1), sid(n), "1"),), ()
    if kind == "set_other":
        return (sb.Correction(sb.SET, uid(4), sid(n), "5"),), ()
    if kind == "remove":
        return (sb.Correction(sb.REMOVE, uid(1), sid(n)),), ()
    if kind == "link":
        return ((), (link_ruling(uid(4), hardcover, "5", name),)) if hardcover is not None else None
    if kind == "name":
        return (), (name_ruling(ref, f"The {name} Books"),)
    if kind == "not_a_series":
        return (), (not_a_series(ref),)
    return (), (restore_ruling(ref),)


def _hardcover_says_w1_is_in_a(a_has_id: bool) -> tuple[sb.Answer, ...]:
    if not a_has_id:
        return ()
    title = "Glass Book 1"
    return (answer(uid(1), work(title), found(raw(A_HC, "Glass Saga", 1), raw(C_HC, "Tide", 7), book_id=9001)),)


def _generated() -> list[Scenario]:
    scenarios = []
    for kind, target, a_has_id, b_has_id, ref_style, merge_style, phase, w1_in_b, asked, w4_author in itertools.product(
        LINE_KINDS,
        ("merged", "kept"),
        (True, False),
        (True, False),
        ("row", "hardcover"),
        ("row", "hardcover"),
        ("together", "line_first", "merge_first"),
        ("same", "other", "no"),
        (False, True),
        (WRITER, OTHER_WRITER),
    ):
        n = 1 if target == "merged" else 2
        hardcover = (A_HC if a_has_id else None) if n == 1 else (B_HC if b_has_id else None)
        if ref_style == "hardcover" and hardcover is None:
            continue
        if merge_style == "hardcover" and not a_has_id:
            continue
        if asked and not a_has_id:
            continue
        if kind not in ("set_same", "remove") and w1_in_b != "no":
            continue  # W1's place in B only matters to the lines about W1
        if kind in ("set_same", "set_other", "remove") and ref_style == "hardcover":
            continue  # a correction names a row by its id only
        if w4_author != WRITER and kind not in ("set_other", "link"):
            continue  # only those lines are about W4
        line = _line(kind, n, _ref(n, hardcover, ref_style), hardcover)
        if line is None:
            continue
        corrections, rulings = line
        merge = merge_ruling(_ref(1, A_HC if a_has_id else None, merge_style), sid(2))
        answers = _hardcover_says_w1_is_in_a(a_has_id) if asked else ()
        dismissed = ("A" if n == 1 else "B") if kind == "restore" else None
        catalog = _catalog(
            a_has_id=a_has_id, b_has_id=b_has_id, w1_in_b=w1_in_b, dismissed=dismissed, w4_author=w4_author
        )
        line_file = File(corrections, rulings, answers)
        merge_file = File((), (merge,), answers)
        both = File(corrections, (*rulings, merge), answers)
        phases = {
            "together": [both],
            "line_first": [line_file, both],
            "merge_first": [merge_file, both],
        }[phase]
        name = (
            f"{kind}-{target}-A{'hc' if a_has_id else 'idless'}-B{'hc' if b_has_id else 'idless'}"
            f"-line_by_{ref_style}-merge_by_{merge_style}-{phase}-w1_in_b_{w1_in_b}{'-asked' if asked else ''}"
            f"{'-two_authors' if w4_author != WRITER else ''}"
        )
        scenarios.append(Scenario(name, catalog, phases))
    return scenarios


def _remedies() -> list[Scenario]:
    """The runbook's remedy for a book that must stay out of the survivor: `remove W A` and
    `remove W B` with `merge A into B`, in one file or added after the removal of A."""
    scenarios = []
    for a_has_id, b_has_id, w1_in_b, asked in itertools.product(
        (True, False), (True, False), ("same", "other", "no"), (False, True)
    ):
        if asked and not a_has_id:
            continue
        catalog = _catalog(a_has_id=a_has_id, b_has_id=b_has_id, w1_in_b=w1_in_b)
        answers = _hardcover_says_w1_is_in_a(a_has_id) if asked else ()
        remove_a, remove_b = sb.Correction(sb.REMOVE, uid(1), sid(1)), sb.Correction(sb.REMOVE, uid(1), sid(2))
        file = File((remove_a, remove_b), (merge_ruling(sid(1), sid(2)),), answers)
        tag = f"A{'hc' if a_has_id else 'idless'}-B{'hc' if b_has_id else 'idless'}-w1_in_b_{w1_in_b}"
        tag += "-asked" if asked else ""
        scenarios.append(Scenario(f"remedy_one_file-{tag}", catalog, [file]))
        scenarios.append(Scenario(f"remedy_after_remove-{tag}", catalog, [File((remove_a,), (), answers), file]))
    return scenarios


# --- merge chains and several kinds at once -------------------------------------------------------------


def _chain_catalog(*, b_has_id: bool) -> sb.Catalog:
    rows = (
        row(1, "Alpha", "alpha", A_HC),
        row(2, "Beta", "beta", B_HC if b_has_id else None),
        row(3, "Gamma", "gamma", C_HC),
        row(4, "Delta", "delta"),
    )
    links = {uid(1): (stored(1, 1),), uid(2): (stored(2, 2),), uid(3): (stored(3, 3),), uid(4): (stored(4, 4),)}
    works = {uid(n): work(f"Chain Book {n}") for n in (1, 2, 3, 4)}
    return sb.Catalog(works, rows, links)


def _chains() -> list[Scenario]:
    scenarios = []
    for b_has_id, style in itertools.product((True, False), ("row", "hardcover")):
        a = _ref(1, A_HC, style)
        b = _ref(2, B_HC if b_has_id else None, style)
        c = _ref(3, C_HC, style)
        ab, bc, cd = merge_ruling(a, b), merge_ruling(b, c), merge_ruling(c, sid(4))
        catalog = _chain_catalog(b_has_id=b_has_id)
        tag = f"B{'hc' if b_has_id else 'idless'}-by_{style}"
        scenarios += [
            Scenario(f"chain_ab_bc_together-{tag}", catalog, [File(rulings=(ab, bc))]),
            Scenario(f"chain_ab_then_bc-{tag}", catalog, [File(rulings=(ab,)), File(rulings=(ab, bc))]),
            Scenario(f"chain_three_together-{tag}", catalog, [File(rulings=(ab, bc, cd))]),
            Scenario(
                f"chain_three_in_three_runs-{tag}",
                catalog,
                [File(rulings=(ab,)), File(rulings=(ab, bc)), File(rulings=(ab, bc, cd))],
            ),
            Scenario(f"chain_reverse_order_together-{tag}", catalog, [File(rulings=(bc, ab))]),
            Scenario(f"chain_three_reverse_order-{tag}", catalog, [File(rulings=(cd, bc, ab))]),
            Scenario(
                f"chain_with_link_through_the_first_id-{tag}",
                catalog,
                [File(rulings=(ab,)), File(rulings=(ab, bc, link_ruling(uid(4), A_HC, "9", "Alpha")))],
            ),
        ]
    return scenarios


def _combinations() -> list[Scenario]:
    scenarios = []
    for a_has_id, b_has_id in itertools.product((True, False), repeat=2):
        catalog = _catalog(a_has_id=a_has_id, b_has_id=b_has_id, w1_in_b="other")
        merge = merge_ruling(sid(1), sid(2))
        remove_name = File((sb.Correction(sb.REMOVE, uid(1), sid(1)),), (name_ruling(sid(1), "The Glass Saga"), merge))
        tag = f"A{'hc' if a_has_id else 'idless'}-B{'hc' if b_has_id else 'idless'}"
        scenarios.append(Scenario(f"remove_merge_name-{tag}", catalog, [remove_name]))
        scenarios.append(
            Scenario(
                f"remove_then_merge_name-{tag}",
                catalog,
                [File((sb.Correction(sb.REMOVE, uid(1), sid(1)),)), remove_name],
            )
        )
        if a_has_id:
            link_set = File(
                (sb.Correction(sb.SET, uid(3), sid(2), "4"),),
                (link_ruling(uid(4), A_HC, "5", "Glass Saga"), merge),
            )
            scenarios.append(Scenario(f"link_merge_set_on_another_work-{tag}", catalog, [link_set]))
            scenarios.append(
                Scenario(
                    f"link_then_merge_set_on_another_work-{tag}",
                    catalog,
                    [File(rulings=(link_ruling(uid(4), A_HC, "5", "Glass Saga"),)), link_set],
                )
            )
    return scenarios


SCENARIOS = _generated() + _remedies() + _chains() + _combinations()


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_an_applied_standing_file_is_never_refused_plans_nothing_and_changes_nothing(scenario):
    assert settle(scenario) is None


def test_the_harness_covers_every_line_kind_through_a_merge():
    shapes = {tuple(s.name.split("-")[:2]) for s in SCENARIOS}
    assert {(kind, target) for kind in LINE_KINDS for target in ("merged", "kept")} <= shapes
    assert len(SCENARIOS) > 200


# --- explicit end states for the few that matter ------------------------------------------------------------


def _after(catalog: sb.Catalog, *files: File) -> sb.Plan:
    plan = None
    for file in files:
        plan = sb.plan_backfill(catalog, file.inputs())
        catalog = plan.after
    assert plan is not None
    return plan


def test_a_standing_remove_of_the_merged_row_never_deletes_the_books_link_to_the_survivor():
    """The owner's real case: `remove <There Is No Devil> <Sinners>` stands in the file; then
    "Sinners" (a label's id-less row) is merged into "Sinners Duet". The book's link to the
    duet is right and must stay, and the sources may still write it."""
    works = {uid(1): work("Kingmaker"), uid(2): work("There Is No Devil")}
    duet, sinners = row(1, "Sinners Duet", "sinners duet", 777), row(2, "Sinners", "sinners")
    links = {uid(1): (stored(1, 1, source=OPERATOR),), uid(2): (stored(1, 2), stored(2, 2, source=TITLE_LABEL))}
    catalog = sb.Catalog(works, (duet, sinners), links)
    standing = (sb.Correction(sb.SET, uid(1), sid(1), "1"), sb.Correction(sb.REMOVE, uid(2), sid(2)))
    removed = _after(catalog, File(standing))
    assert removed.after.links[uid(2)] == (stored(1, 2),)

    merged = _after(removed.after, File(standing, (merge_ruling(sid(2), sid(1)),)))
    later = sb.plan_backfill(merged.after, File(standing, (merge_ruling(sid(2), sid(1)),)).inputs())

    assert later.operations() == []
    assert later.after.links[uid(2)] == (stored(1, 2),)
    entry = next(e for e in later.sections["corrections"] if e["line"].startswith("remove"))
    assert (entry["operation"], entry["series_id"]) == ("superseded_by_merge", sid(1))
    # The sources may write the duet link again: the superseded remove holds nothing back.
    without = replace(merged.after, links={**merged.after.links, uid(2): ()})
    asked = sb.plan_backfill(
        without,
        File(
            standing,
            (merge_ruling(sid(2), sid(1)),),
            (answer(uid(2), works[uid(2)], found(raw(777, "Sinners Duet", 2))),),
        ).inputs(),
    )
    assert [token[:3] for token in asked.operations()] == [("link", uid(2), sid(1))]


def test_a_two_long_merge_chain_applied_is_in_force_on_every_later_run():
    catalog = _chain_catalog(b_has_id=False)
    file = File(rulings=(merge_ruling(sid(1), sid(2)), merge_ruling(sid(2), sid(3))))

    applied = _after(catalog, file)
    later = sb.plan_backfill(applied.after, file.inputs())

    assert later.operations() == []
    assert [e["operation"] for e in later.sections["rulings"]] == ["merge_in_force", "merge_in_force"]
    assert {str(r.id) for r in applied.after.series} == {sid(3), sid(4)}


def test_a_new_merge_line_naming_the_survivor_through_a_merged_id_still_refuses():
    """Not in force, not settled: "merge D into <an id merged into C>" where D is still its
    own row is a new line that names the row to keep by an id that is no longer its own."""
    catalog = _chain_catalog(b_has_id=True)
    applied = _after(catalog, File(rulings=(merge_ruling(sid(2), sid(3)),)))
    with pytest.raises(PlanError, match="row to keep is named through an id"):
        sb.plan_backfill(
            applied.after, File(rulings=(merge_ruling(sid(2), sid(3)), merge_ruling(sid(4), sid(2)))).inputs()
        )
