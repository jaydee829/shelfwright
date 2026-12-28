"""The GH #203 author-credit planner, on in-memory catalogs (no database).

Each test states the catalog, plans, and checks the whole operation list or the part of it the
case is about, plus what the reviewer is shown. The database round trip, the locks and the
drift gate against real rows are in test/integration/test_author_credit_repair_db.py."""

from __future__ import annotations

import json

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import author_credit_repair as acr
from agentic_librarian.etl.author_credit_repair import Catalog, PlanError, PlanInputs, plan_repair
from agentic_librarian.style_vocab.service import StyleHolding


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


W_BLACK, W_TOMORROW, W_BEYOND, W_OTHER, W_SOLO, W_FARM = (uid(900 + i) for i in range(6))
TITLES = {
    W_BLACK: "Black & Blue",
    W_TOMORROW: "Tomorrow, and Tomorrow, and Tomorrow",
    W_BEYOND: "What Lies Beyond",
    W_OTHER: "A Second Book",
    W_SOLO: "Only the Combined Credit",
    W_FARM: "Beware of Chicken",
}
PATTERSON, FOX, COMBINED = uid(1), uid(2), uid(3)
ROBERTSON, ROBERTSON_W, WOODS = uid(4), uid(5), uid(6)
ZEVIN, AZZARELLO = uid(7), uid(8)
SOCIETY, KING_JR = uid(9), uid(10)
FARMER_COMBINED = uid(11)


def catalog(authors: dict[str, str], links: set[tuple[str, str, str]], **extra) -> Catalog:
    return Catalog(authors=authors, links=frozenset(links), titles=TITLES, **extra)


def ops(plan, name: str) -> list[tuple]:
    return sorted(token for token in plan.operations() if token[0] == name)


# --- combined credits -------------------------------------------------------------------------------


def test_a_combined_credit_beside_its_real_authors_is_dropped_and_retired():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson & Candice Fox"},
        {(W_BLACK, PATTERSON, "Author"), (W_BLACK, FOX, "Author"), (W_BLACK, COMBINED, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == sorted(
        [
            (acr.DROP_LINK, W_BLACK, COMBINED, "Author"),
            (acr.RETIRE_COMBINED, COMBINED),
            (acr.RECOMPUTE_PROFILE, FOX),
            (acr.RECOMPUTE_PROFILE, PATTERSON),
        ]
    )
    [section] = plan.sections["combined_credits"]
    assert [p["author_id"] for p in section["parts"]] == [PATTERSON, FOX]


def test_a_work_whose_only_author_is_the_combined_row_gets_the_real_authors():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson, Candice Fox"},
        {(W_SOLO, COMBINED, "Author"), (W_OTHER, PATTERSON, "Author"), (W_BLACK, FOX, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.link_ops == [
        (acr.ADD_LINK, W_SOLO, PATTERSON, "Author"),
        (acr.ADD_LINK, W_SOLO, FOX, "Author"),
        (acr.DROP_LINK, W_SOLO, COMBINED, "Author"),
    ]


def test_a_combined_credit_keeps_the_role_of_each_link():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson and Candice Fox"},
        {(W_SOLO, COMBINED, "Editor"), (W_SOLO, PATTERSON, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert ops(plan, acr.ADD_LINK) == sorted(
        [(acr.ADD_LINK, W_SOLO, PATTERSON, "Editor"), (acr.ADD_LINK, W_SOLO, FOX, "Editor")]
    )


def test_a_combined_credits_style_data_is_deleted_never_moved():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson & Candice Fox"},
        {(W_BLACK, COMBINED, "Author")},
        holdings={COMBINED: StyleHolding(5, "tagged", 4)},
    )
    plan = plan_repair(cat, PlanInputs())
    assert ops(plan, acr.DROP_STYLE_TAGS) == [(acr.DROP_STYLE_TAGS, COMBINED, "")]
    assert ops(plan, acr.STYLE_ROWS) == [(acr.STYLE_ROWS, COMBINED, "5", "tagged", "4", "")]
    assert ops(plan, acr.MOVE_STYLE_TAGS) == []


def test_a_duplicated_credit_with_no_row_for_its_name_creates_one():
    cat = catalog({FARMER_COMBINED: "Casualfarmer, CasualFarmer"}, {(W_FARM, FARMER_COMBINED, "Author")})
    plan = plan_repair(cat, PlanInputs())
    assert plan.creates == [("casualfarmer", "Casualfarmer")]
    assert plan.link_ops == [
        (acr.ADD_LINK, W_FARM, "new:casualfarmer", "Author"),
        (acr.DROP_LINK, W_FARM, FARMER_COMBINED, "Author"),
    ]
    assert (acr.RECOMPUTE_PROFILE, "new:casualfarmer") in plan.operations()


def test_a_duplicated_credit_uses_the_existing_row():
    farmer = uid(12)
    cat = catalog(
        {FARMER_COMBINED: "Casualfarmer, CasualFarmer", farmer: "Casualfarmer"},
        {(W_FARM, FARMER_COMBINED, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.creates == []
    assert ops(plan, acr.ADD_LINK) == [(acr.ADD_LINK, W_FARM, farmer, "Author")]


def test_a_partial_match_is_report_only_unless_creation_is_asked_for():
    cat = catalog(
        {PATTERSON: "James Patterson", COMBINED: "James Patterson & Candice Fox"},
        {(W_BLACK, COMBINED, "Author")},
    )
    plain = plan_repair(cat, PlanInputs())
    assert plain.operations() == []
    assert plain.report_only["combined_credit_partial"] == [
        {
            "author_id": COMBINED,
            "name": "James Patterson & Candice Fox",
            "parts": ["James Patterson", "Candice Fox"],
            "parts_without_a_row": ["Candice Fox"],
        }
    ]
    creating = plan_repair(cat, PlanInputs(create_missing_authors=True))
    assert creating.creates == [("candice fox", "Candice Fox")]
    assert ops(creating, acr.ADD_LINK) == sorted(
        [(acr.ADD_LINK, W_BLACK, PATTERSON, "Author"), (acr.ADD_LINK, W_BLACK, "new:candice fox", "Author")]
    )


def test_creation_never_applies_when_no_part_matches():
    cat = catalog({COMBINED: "Jane Invented & John Madeup"}, {(W_BLACK, COMBINED, "Author")})
    plan = plan_repair(cat, PlanInputs(create_missing_authors=True))
    assert plan.operations() == []
    assert plan.report_only["separator_names_left_alone"] == [
        {"author_id": COMBINED, "name": "Jane Invented & John Madeup", "reason": "parts_match_no_author"}
    ]


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("Royston and District Local History Society", "organization"),
        ("Ware, Ruth", "last_first"),
        ("Le Guin, Ursula K.", "last_first"),
    ],
)
def test_organizations_and_last_first_names_are_left_alone_even_when_parts_exist(name, reason):
    # Rows exist for every part, which a bare split would take as proof of a combined credit.
    parts = {uid(30): "Royston", uid(31): "District Local History Society", uid(32): "Ware", uid(33): "Ruth"}
    parts |= {uid(34): "Le Guin", uid(35): "Ursula K."}
    cat = catalog({SOCIETY: name, **parts}, {(W_OTHER, SOCIETY, "Author")})
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    assert {"author_id": SOCIETY, "name": name, "reason": reason} in plan.report_only["separator_names_left_alone"]


def test_a_suffix_is_not_a_second_author():
    king = uid(13)
    cat = catalog(
        {KING_JR: "Martin Luther King, Jr.", king: "Martin Luther King"},
        {(W_OTHER, KING_JR, "Author"), (W_BLACK, king, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []


def test_an_excluded_author_is_left_alone():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson & Candice Fox"},
        {(W_BLACK, COMBINED, "Author")},
    )
    for excluded in (COMBINED, FOX):
        plan = plan_repair(cat, PlanInputs(exclude_authors=(excluded,)))
        assert plan.operations() == []
        assert [e["author_id"] for e in plan.report_only["combined_credit_excluded"]] == [COMBINED]


# --- near-duplicates --------------------------------------------------------------------------------


def test_near_duplicates_on_one_work_merge_onto_the_better_linked_row():
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"},
        {
            (W_BEYOND, ROBERTSON, "Author"),
            (W_BEYOND, ROBERTSON_W, "Author"),
            (W_OTHER, ROBERTSON_W, "Author"),
            (W_SOLO, ROBERTSON, "Narrator"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    # Equal links (2 each): the longer name survives.
    assert plan.operations() == sorted(
        [
            (acr.DROP_LINK, W_BEYOND, ROBERTSON, "Author"),
            (acr.REPOINT_LINK, W_SOLO, ROBERTSON, ROBERTSON_W, "Narrator"),
            (acr.MERGE_AUTHOR, ROBERTSON, ROBERTSON_W),
            (acr.RECOMPUTE_PROFILE, ROBERTSON_W),
        ]
    )
    [group] = plan.sections["near_duplicates"]
    assert group["merged"][0]["basis"] == "initials"
    assert {w["work_id"] for w in group["merged"][0]["works"]} == {W_BEYOND, W_SOLO}


def test_more_links_wins_over_a_longer_name():
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"},
        {(W_BEYOND, ROBERTSON, "Author"), (W_BEYOND, ROBERTSON_W, "Author"), (W_OTHER, ROBERTSON, "Author")},
    )
    assert ops(plan_repair(cat, PlanInputs()), acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, ROBERTSON_W, ROBERTSON)]


def test_names_on_different_works_are_never_merged():
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"},
        {(W_BEYOND, ROBERTSON, "Author"), (W_OTHER, ROBERTSON_W, "Author")},
    )
    assert plan_repair(cat, PlanInputs()).operations() == []


def test_a_tied_spelling_difference_is_left_for_the_operator():
    typo = uid(14)
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", typo: "Grabrielle Zevin"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, typo, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    [entry] = plan.report_only["near_duplicate_needs_decision"]
    assert {a["name"] for a in entry["authors"]} == {"Gabrielle Zevin", "Grabrielle Zevin"}


def test_a_spelling_difference_merges_onto_the_better_linked_spelling():
    typo = uid(14)
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", typo: "Grabrielle Zevin"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, typo, "Author"), (W_OTHER, ZEVIN, "Author")},
    )
    assert ops(plan_repair(cat, PlanInputs()), acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, typo, ZEVIN)]


def test_style_rows_follow_the_house_merge_rule():
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"},
        {(W_BEYOND, ROBERTSON, "Author"), (W_BEYOND, ROBERTSON_W, "Author"), (W_OTHER, ROBERTSON_W, "Author")},
        holdings={ROBERTSON: StyleHolding(3, "tagged", 2)},
    )
    plan = plan_repair(cat, PlanInputs())
    # The survivor has no tags: it takes the loser's (and its record); the blend is derived.
    assert ops(plan, acr.MOVE_STYLE_TAGS) == [(acr.MOVE_STYLE_TAGS, ROBERTSON, ROBERTSON_W)]
    with_own = catalog(
        cat.authors,
        set(cat.links),
        holdings={ROBERTSON: StyleHolding(3, "tagged"), ROBERTSON_W: StyleHolding(4, "tagged")},
    )
    assert ops(plan_repair(with_own, PlanInputs()), acr.DROP_STYLE_TAGS) == [
        (acr.DROP_STYLE_TAGS, ROBERTSON, ROBERTSON_W)
    ]


def test_a_combined_part_that_is_a_merged_duplicate_resolves_to_the_survivor():
    combined = uid(15)
    cat = catalog(
        {
            ROBERTSON: "Edward Robertson",
            ROBERTSON_W: "Edward W. Robertson",
            WOODS: "Harper L. Woods",
            combined: "Edward Robertson & Harper L. Woods",
        },
        {
            (W_BEYOND, ROBERTSON, "Author"),
            (W_BEYOND, ROBERTSON_W, "Author"),
            (W_OTHER, ROBERTSON_W, "Author"),
            (W_SOLO, combined, "Author"),
            (W_BLACK, WOODS, "Author"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    assert ops(plan, acr.ADD_LINK) == sorted(
        [(acr.ADD_LINK, W_SOLO, ROBERTSON_W, "Author"), (acr.ADD_LINK, W_SOLO, WOODS, "Author")]
    )
    assert ROBERTSON not in {token[2] for token in ops(plan, acr.ADD_LINK)}
    deleted = {token[1] for token in plan.deletes}
    survivors = {token[2] for token in plan.link_ops if token[0] == acr.ADD_LINK}
    assert not deleted & survivors  # no survivor is itself retired


# --- operator-named removals ------------------------------------------------------------------------


def test_a_removed_link_whose_author_has_no_other_work_retires_the_author():
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", AZZARELLO: "Brian Azzarello"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Author")},
        holdings={AZZARELLO: StyleHolding(0, "not_enough_evidence")},
    )
    plan = plan_repair(cat, PlanInputs(remove_links=((W_TOMORROW, AZZARELLO, "Author"),)))
    assert plan.operations() == sorted(
        [
            (acr.REMOVE_LINK, W_TOMORROW, AZZARELLO, "Author"),
            (acr.STYLE_ROWS, AZZARELLO, "0", "not_enough_evidence", "0", ""),
            (acr.DROP_STYLE_TAGS, AZZARELLO, ""),
            (acr.RETIRE_ORPHAN, AZZARELLO),
        ]
    )


def test_a_removed_link_whose_author_has_other_works_keeps_the_author():
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", AZZARELLO: "Brian Azzarello"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Author"), (W_OTHER, AZZARELLO, "Author")},
    )
    plan = plan_repair(cat, PlanInputs(remove_links=((W_TOMORROW, AZZARELLO, "Author"),)))
    assert plan.operations() == sorted(
        [(acr.REMOVE_LINK, W_TOMORROW, AZZARELLO, "Author"), (acr.RECOMPUTE_PROFILE, AZZARELLO)]
    )


@pytest.mark.parametrize(
    ("removals", "message"),
    [
        (((W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Illustrator")), "no contributor"),
        (((W_TOMORROW, ZEVIN, "Author"),), "no Author credit"),
        (((W_TOMORROW, ZEVIN, "Narrator"),), "no such work_contributors row"),
        (((W_TOMORROW, AZZARELLO, "Illustrator"), (W_TOMORROW, AZZARELLO, "Illustrator")), "more than once"),
    ],
)
def test_removals_that_cannot_be_planned_refuse(removals, message):
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", AZZARELLO: "Brian Azzarello"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Illustrator")},
    )
    with pytest.raises(PlanError, match=message):
        plan_repair(cat, PlanInputs(remove_links=removals))


def test_a_removal_that_a_split_would_undo_refuses():
    cat = catalog(
        {PATTERSON: "James Patterson", FOX: "Candice Fox", COMBINED: "James Patterson & Candice Fox"},
        {(W_BLACK, COMBINED, "Author"), (W_BLACK, FOX, "Author"), (W_OTHER, PATTERSON, "Author")},
    )
    with pytest.raises(PlanError, match="conflicting"):
        plan_repair(cat, PlanInputs(remove_links=((W_BLACK, FOX, "Author"),)))


def test_removing_an_excluded_authors_link_refuses():
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", AZZARELLO: "Brian Azzarello"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Author")},
    )
    with pytest.raises(PlanError, match="excluded"):
        plan_repair(cat, PlanInputs(exclude_authors=(AZZARELLO,), remove_links=((W_TOMORROW, AZZARELLO, "Author"),)))


# --- report-only review list ------------------------------------------------------------------------


def test_contributor_review_lists_one_work_contributors_unless_corroborated():
    cat = catalog(
        {
            ZEVIN: "Gabrielle Zevin",
            AZZARELLO: "Brian Azzarello",
            PATTERSON: "James Patterson",
            FOX: "Candice Fox",
            uid(16): "James Patterson & Candice Fox & Unmatched Person",
        },
        {
            (W_TOMORROW, ZEVIN, "Author"),
            (W_OTHER, ZEVIN, "Author"),
            (W_TOMORROW, AZZARELLO, "Author"),
            (W_BLACK, PATTERSON, "Author"),
            (W_OTHER, PATTERSON, "Author"),
            (W_BLACK, FOX, "Author"),
            (W_BLACK, uid(16), "Author"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    review = plan.report_only["contributor_review"]
    assert [(r["work_id"], r["author_id"]) for r in review] == [(W_TOMORROW, AZZARELLO)]
    assert review[0]["remove_line"] == f"{W_TOMORROW} {AZZARELLO} Author"
    # The review line round-trips into a removal.
    assert acr.parse_remove_links_file(review[0]["remove_line"] + "\n") == ((W_TOMORROW, AZZARELLO, "Author"),)


def test_a_group_holding_two_conflicting_names_is_left_for_the_operator():
    # Each initialed name is a near-duplicate of the bare one, but W and Q are two people.
    robertson_q = uid(21)
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson", robertson_q: "Edward Q. Robertson"},
        {
            (W_BEYOND, ROBERTSON, "Author"),
            (W_BEYOND, ROBERTSON_W, "Author"),
            (W_OTHER, ROBERTSON, "Author"),
            (W_OTHER, robertson_q, "Author"),
            (W_SOLO, ROBERTSON, "Author"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    [entry] = plan.report_only["near_duplicate_needs_decision"]
    assert {a["author_id"] for a in entry["authors"]} == {ROBERTSON, ROBERTSON_W, robertson_q}


def test_a_rescout_of_the_same_size_changes_the_style_token():
    authors = {AZZARELLO: "Brian Azzarello", ZEVIN: "Gabrielle Zevin"}
    links = {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Author")}
    inputs = PlanInputs(remove_links=((W_TOMORROW, AZZARELLO, "Author"),))
    holding = {AZZARELLO: StyleHolding(2, "tagged", 2)}
    before = plan_repair(catalog(authors, links, holdings=holding, style_fingerprints={AZZARELLO: "aaaa"}), inputs)
    after = plan_repair(catalog(authors, links, holdings=holding, style_fingerprints={AZZARELLO: "bbbb"}), inputs)
    assert ops(before, acr.STYLE_ROWS) == [(acr.STYLE_ROWS, AZZARELLO, "2", "tagged", "2", "aaaa")]
    assert set(before.operations()) != set(after.operations())


def test_a_scout_stored_on_a_merge_survivor_changes_the_plan():
    # The survivor had nothing; a MOVE would delete a record stored on it since the report.
    authors = {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"}
    links = {(W_BEYOND, ROBERTSON, "Author"), (W_BEYOND, ROBERTSON_W, "Author"), (W_OTHER, ROBERTSON_W, "Author")}
    loser = {ROBERTSON: StyleHolding(3, "tagged")}
    before = plan_repair(catalog(authors, links, holdings=loser), PlanInputs())
    after = plan_repair(
        catalog(
            authors,
            links,
            holdings={**loser, ROBERTSON_W: StyleHolding(0, "not_enough_evidence")},
            style_fingerprints={ROBERTSON_W: "cccc"},
        ),
        PlanInputs(),
    )
    assert ops(before, acr.MOVE_STYLE_TAGS) == ops(after, acr.MOVE_STYLE_TAGS)  # the rule alone cannot see it
    assert (acr.STYLE_ROWS, ROBERTSON_W, "0", "not_enough_evidence", "0", "cccc") in after.operations()
    assert set(after.operations()) != set(before.operations())


PARRY_CAPS, PARRY = uid(40), uid(41)
ST_CLAIR_SPACED, ST_CLAIR = uid(42), uid(43)
DARE, DARE_ACCENT = uid(44), uid(45)
DIAZ, DIAZ_ACCENT = uid(46), uid(47)
ZEVIN_TYPO = uid(48)


def _pair(more_linked: tuple[str, str], fewer_linked: tuple[str, str]) -> Catalog:
    """Two names on W_BEYOND; the first also on W_OTHER and W_SOLO, so it has more links."""
    (a, a_name), (b, b_name) = more_linked, fewer_linked
    return catalog(
        {a: a_name, b: b_name},
        {(W_BEYOND, a, "Author"), (W_BEYOND, b, "Author"), (W_OTHER, a, "Author"), (W_SOLO, a, "Author")},
    )


@pytest.mark.parametrize(
    ("more_linked", "fewer_linked", "renamed_to"),
    [
        ((PARRY_CAPS, "H. G. PARRY"), (PARRY, "H.G. Parry"), "H.G. Parry"),
        ((ST_CLAIR_SPACED, "Scarlett St.  Clair"), (ST_CLAIR, "Scarlett St Clair"), "Scarlett St Clair"),
    ],
)
def test_a_badly_formed_survivor_takes_the_well_formed_name(more_linked, fewer_linked, renamed_to):
    plan = plan_repair(_pair(more_linked, fewer_linked), PlanInputs())
    # The better-linked row stays; only its name changes.
    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, fewer_linked[0], more_linked[0])]
    assert ops(plan, acr.RENAME_AUTHOR) == [(acr.RENAME_AUTHOR, more_linked[0], more_linked[1], renamed_to)]
    [group] = plan.sections["near_duplicates"]
    assert group["survivor"]["name_after"] == renamed_to


@pytest.mark.parametrize(
    ("more_linked", "fewer_linked"),
    [
        # Accents are not a hygiene rule: his books print "Hernan Diaz".
        ((DIAZ, "Hernan Diaz"), (DIAZ_ACCENT, "Hernán Díaz")),
        ((DARE, "Abi Dare"), (DARE_ACCENT, "Abi Daré")),
    ],
)
def test_a_well_formed_survivor_keeps_its_name(more_linked, fewer_linked):
    plan = plan_repair(_pair(more_linked, fewer_linked), PlanInputs())
    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, fewer_linked[0], more_linked[0])]
    assert ops(plan, acr.RENAME_AUTHOR) == []


def test_the_operator_picks_the_surviving_row_and_name():
    plan = plan_repair(_pair((DARE, "Abi Dare"), (DARE_ACCENT, "Abi Daré")), PlanInputs(survivors=(DARE_ACCENT,)))
    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, DARE, DARE_ACCENT)]
    assert ops(plan, acr.RENAME_AUTHOR) == []
    assert ops(plan, acr.REPOINT_LINK) == sorted(
        [
            (acr.REPOINT_LINK, W_OTHER, DARE, DARE_ACCENT, "Author"),
            (acr.REPOINT_LINK, W_SOLO, DARE, DARE_ACCENT, "Author"),
        ]
    )
    [group] = plan.sections["near_duplicates"]
    assert group["survivor"]["chosen_by"] == "operator"


def test_the_operator_resolves_a_tied_spelling_pair():
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", ZEVIN_TYPO: "Grabrielle Zevin"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, ZEVIN_TYPO, "Author")},
    )
    assert plan_repair(cat, PlanInputs()).operations() == []
    plan = plan_repair(cat, PlanInputs(survivors=(ZEVIN,)))
    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, ZEVIN_TYPO, ZEVIN)]
    assert plan.report_only["near_duplicate_needs_decision"] == []


def test_an_operator_survivor_wins_over_name_hygiene():
    plan = plan_repair(_pair((PARRY_CAPS, "H. G. PARRY"), (PARRY, "H.G. Parry")), PlanInputs(survivors=(PARRY_CAPS,)))
    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, PARRY, PARRY_CAPS)]
    assert ops(plan, acr.RENAME_AUTHOR) == []


@pytest.mark.parametrize(
    ("survivors", "message"),
    [
        ((AZZARELLO,), "no detected near-duplicate group"),  # a real author, but in no group
        ((uid(99),), "does not exist"),
        ((DARE, DARE_ACCENT), "more than one survivor"),
        ((DARE, DARE), "more than once"),
    ],
)
def test_a_survivor_that_matches_no_detected_group_refuses(survivors, message):
    cat = catalog(
        {DARE: "Abi Dare", DARE_ACCENT: "Abi Daré", AZZARELLO: "Brian Azzarello"},
        {(W_BEYOND, DARE, "Author"), (W_BEYOND, DARE_ACCENT, "Author"), (W_TOMORROW, AZZARELLO, "Author")},
    )
    with pytest.raises(PlanError, match=message):
        plan_repair(cat, PlanInputs(survivors=survivors))


def test_a_survivor_cannot_resolve_a_group_with_conflicting_names():
    robertson_q = uid(21)
    cat = catalog(
        {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson", robertson_q: "Edward Q. Robertson"},
        {
            (W_BEYOND, ROBERTSON, "Author"),
            (W_BEYOND, ROBERTSON_W, "Author"),
            (W_OTHER, ROBERTSON, "Author"),
            (W_OTHER, robertson_q, "Author"),
        },
    )
    with pytest.raises(PlanError, match="not near-duplicates of each other"):
        plan_repair(cat, PlanInputs(survivors=(ROBERTSON,)))


def test_the_archive_scope_names_every_style_row_the_apply_deletes():
    cat = catalog(
        {
            ROBERTSON: "Edward Robertson",
            ROBERTSON_W: "Edward W. Robertson",
            PATTERSON: "James Patterson",
            FOX: "Candice Fox",
            COMBINED: "James Patterson & Candice Fox",
        },
        {
            (W_BEYOND, ROBERTSON, "Author"),
            (W_BEYOND, ROBERTSON_W, "Author"),
            (W_OTHER, ROBERTSON_W, "Author"),
            (W_BLACK, COMBINED, "Author"),
        },
        holdings={
            ROBERTSON: StyleHolding(3, "tagged", 2),  # moves to the survivor
            ROBERTSON_W: StyleHolding(0, "not_enough_evidence"),  # its record is replaced by the move
            COMBINED: StyleHolding(4, "tagged", 1),  # dropped
        },
    )
    scope = plan_repair(cat, PlanInputs()).archive_scope()
    assert scope == {
        "scouted_style_tags": [COMBINED],
        "scout_records": sorted([COMBINED, ROBERTSON_W]),
        "blended_profiles": sorted([COMBINED, ROBERTSON]),
    }


def test_two_combined_shaped_rows_are_never_merged_as_near_duplicates():
    # Neither can be split (no row for Candice Fox), and their texts differ by one initial.
    first, second = uid(19), uid(20)
    cat = catalog(
        {
            PATTERSON: "James Patterson",
            first: "James Patterson, Candice Fox",
            second: "James Patterson, Candice J. Fox",
        },
        {(W_BLACK, first, "Author"), (W_BLACK, second, "Author"), (W_OTHER, PATTERSON, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    assert {e["author_id"] for e in plan.report_only["combined_credit_partial"]} == {first, second}


def test_a_word_order_variant_merges_onto_the_name_without_a_comma():
    reversed_name = uid(17)
    cat = catalog(
        {ROBERTSON: "Edward Robertson", reversed_name: "Robertson, Edward"},
        {(W_BEYOND, ROBERTSON, "Author"), (W_BEYOND, reversed_name, "Author")},
    )
    assert ops(plan_repair(cat, PlanInputs()), acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, reversed_name, ROBERTSON)]


def test_a_combined_target_retired_as_an_orphan_is_not_recomputed():
    # The combined row has no links, and the operator removed the target's only link.
    combined = uid(18)
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", AZZARELLO: "Brian Azzarello", combined: "Brian Azzarello & Gabrielle Zevin"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, AZZARELLO, "Author")},
    )
    plan = plan_repair(cat, PlanInputs(remove_links=((W_TOMORROW, AZZARELLO, "Author"),)))
    assert (acr.RETIRE_ORPHAN, AZZARELLO) in plan.operations()
    assert (acr.RECOMPUTE_PROFILE, AZZARELLO) not in plan.operations()
    assert (acr.RETIRE_COMBINED, combined) in plan.operations()


# --- tokens, report and drift -----------------------------------------------------------------------


def test_an_operation_flip_on_the_same_link_is_a_different_token():
    authors = {ROBERTSON: "Edward Robertson", ROBERTSON_W: "Edward W. Robertson"}
    base = {(W_BEYOND, ROBERTSON, "Author"), (W_BEYOND, ROBERTSON_W, "Author"), (W_OTHER, ROBERTSON_W, "Author")}
    before = plan_repair(catalog(authors, base | {(W_SOLO, ROBERTSON, "Author")}), PlanInputs())
    # The survivor gains the same (work, role) link: the repoint becomes a drop.
    after = plan_repair(
        catalog(authors, base | {(W_SOLO, ROBERTSON, "Author"), (W_SOLO, ROBERTSON_W, "Author")}), PlanInputs()
    )
    assert (acr.REPOINT_LINK, W_SOLO, ROBERTSON, ROBERTSON_W, "Author") in before.operations()
    assert (acr.DROP_LINK, W_SOLO, ROBERTSON, "Author") in after.operations()
    assert set(after.operations()) != set(before.operations())


def _report(plan) -> str:
    return acr.serialize_report(plan, generated_at="2026-12-13T00:00:00+00:00", database="localhost:5432/db")


def _sample_plan():
    cat = catalog(
        {
            PATTERSON: "James Patterson",
            FOX: "Candice Fox",
            COMBINED: "James Patterson & Candice Fox",
            ZEVIN: "Gabrielle Zevin",
            AZZARELLO: "Brian Azzarello",
        },
        {
            (W_BLACK, PATTERSON, "Author"),
            (W_BLACK, FOX, "Author"),
            (W_BLACK, COMBINED, "Author"),
            (W_TOMORROW, ZEVIN, "Author"),
            (W_TOMORROW, AZZARELLO, "Author"),
            (W_OTHER, AZZARELLO, "Author"),
        },
    )
    inputs = PlanInputs(exclude_authors=(ZEVIN,), remove_links=((W_TOMORROW, AZZARELLO, "Author"),))
    return plan_repair(cat, inputs)


def test_the_report_round_trips_and_states_its_counts():
    plan = _sample_plan()
    text = _report(plan)
    report = acr.parse_report(text)
    assert report.operations == tuple(plan.operations())
    assert report.inputs == plan.inputs
    payload = json.loads(text)
    assert payload["summary"]["combined_credits"] == 1
    assert payload["summary"]["authors_deleted"] == 1
    assert payload["summary"]["by_operation"][acr.DROP_LINK] == 1


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p["operations"].pop(),
        lambda p: p["operations"].append(["drop_link", W_OTHER, PATTERSON, "Author"]),
        lambda p: p["operations"].__setitem__(0, ["repoint_link", *p["operations"][0][1:]]),
        lambda p: p.__setitem__("tool", "isbn-repair-145"),
        lambda p: p.__setitem__("format_version", 1),  # a report from before the survivors input
        lambda p: p.__setitem__("format_version", 2),  # a report from before the legacy styles were retired
        lambda p: p["inputs"].__setitem__("create_missing_authors", "yes"),
        # Inputs are hashed with the operations: an edited input is an edited report.
        lambda p: p["inputs"]["exclude_authors"].clear(),
        lambda p: p["inputs"]["remove_links"].clear(),
        lambda p: p["inputs"]["survivors"].append(PATTERSON),
        lambda p: p["inputs"].__setitem__("create_missing_authors", True),
    ],
)
def test_an_edited_report_is_refused(edit):
    payload = json.loads(_report(_sample_plan()))
    edit(payload)
    with pytest.raises(acr.ReportError):
        acr.parse_report(json.dumps(payload))


def test_a_report_from_before_the_legacy_retirement_is_refused_by_name():
    # Version 2 carried move/drop/delete_legacy_style operations and a legacy archive.
    payload = json.loads(_report(_sample_plan()))
    payload["format_version"] = 2
    with pytest.raises(acr.ReportError, match="before the legacy style tables were retired"):
        acr.parse_report(json.dumps(payload))


@pytest.mark.parametrize("operation", ["move_legacy_style", "drop_legacy_style", "delete_legacy_style"])
def test_a_legacy_style_operation_is_not_an_operation_any_more(operation):
    assert operation not in acr.OPERATIONS
    payload = json.loads(_report(_sample_plan()))
    payload["operations"].append([operation, AZZARELLO, uid(500), "tone"])
    with pytest.raises(acr.ReportError, match="malformed"):
        acr.parse_report(json.dumps(payload))


def test_drift_lists_both_directions():
    error = acr.DriftError([("drop_link", W_OTHER, PATTERSON, "Author")], [("retire_combined", COMBINED)])
    assert "now planned, not in the report" in str(error)
    assert "no longer planned" in str(error)


def test_authors_in_names_only_author_positions():
    tokens = [
        (acr.REMOVE_LINK, W_TOMORROW, AZZARELLO, "Author"),
        (acr.ADD_LINK, W_FARM, "new:casualfarmer", "Author"),
        (acr.REPOINT_LINK, W_SOLO, ROBERTSON, ROBERTSON_W, "Narrator"),
        (acr.DROP_STYLE_TAGS, COMBINED, ""),
        (acr.CREATE_AUTHOR, "casualfarmer", "Casualfarmer"),
    ]
    assert acr.authors_in(tokens) == sorted([AZZARELLO, ROBERTSON, ROBERTSON_W, COMBINED])


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (f"{AZZARELLO}\n# a comment\n\n{ZEVIN}  # trailing\n", tuple(sorted([AZZARELLO, ZEVIN]))),
        ("", ()),
    ],
)
def test_exclude_file(content, expected):
    assert acr.parse_exclude_file(content) == expected


@pytest.mark.parametrize("content", [f"{AZZARELLO}\n{AZZARELLO}\n", "not-a-uuid\n", f"{W_TOMORROW} {AZZARELLO}\n"])
def test_bad_exclude_files_refuse(content):
    with pytest.raises(PlanError):
        acr.parse_exclude_file(content)


@pytest.mark.parametrize(
    "content",
    [
        f"{W_TOMORROW} {AZZARELLO}\n",  # no role
        f"{W_TOMORROW} {AZZARELLO} Author\n{W_TOMORROW} {AZZARELLO} Author\n",
        f"{W_TOMORROW} not-a-uuid Author\n",
    ],
)
def test_bad_remove_links_files_refuse(content):
    with pytest.raises(PlanError):
        acr.parse_remove_links_file(content)


def test_remove_links_file_keeps_roles_with_spaces():
    assert acr.parse_remove_links_file(f"{W_TOMORROW} {AZZARELLO} Cover artist\n") == (
        (W_TOMORROW, AZZARELLO, "Cover artist"),
    )


@pytest.mark.parametrize(
    ("expected", "ok"),
    [(None, True), ("a" * 64, True), ("A" * 64, True), ("b" * 64, False), ("not-a-sha", False)],
)
def test_report_pin(expected, ok):
    if ok:
        acr.check_report_pin("a" * 64, expected)
    else:
        with pytest.raises(acr.RepairRefusedError):
            acr.check_report_pin("a" * 64, expected)


# --- pg-only statements: compile-inspected here, executed in the db_integration suite ---------------


def test_lock_statements():
    assert acr.LOCK_TABLES.text == "LOCK TABLE authors, work_contributors IN SHARE ROW EXCLUSIVE MODE"
    assert acr.TOOL_LOCK.text == "SELECT pg_try_advisory_xact_lock(:namespace, hashtext('author-credit-repair-apply'))"
    # The same key the style re-scout apply holds as a session lock, so the two exclude each other.
    from agentic_librarian.etl import style_rescout

    assert "hashtext('style-rescout-apply')" in acr.NO_RESCOUT_RUNNING.text
    assert "hashtext('style-rescout-apply')" in style_rescout.APPLY_LOCK.text
    assert acr.LOCK_NAMESPACE not in (72, 137, 163, style_rescout.APPLY_LOCK_NAMESPACE)
    assert acr.LOCK_TIMEOUT.text == "SET LOCAL lock_timeout = '10s'"
    assert acr.READ_ONLY_SNAPSHOT.text == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


@pytest.mark.parametrize(
    ("name", "sql"),
    [
        ("authors", "SELECT authors.id, authors.name \nFROM authors"),
        (
            "links",
            "SELECT work_contributors.work_id, work_contributors.author_id, work_contributors.role \nFROM work_contributors",
        ),
        ("titles", "SELECT works.id, works.title \nFROM works"),
    ],
)
def test_catalog_reads_name_their_columns(name, sql):
    compiled = acr.catalog_statements()[name].compile(dialect=postgresql.dialect())
    assert str(compiled) == sql


def test_no_read_touches_a_legacy_style_table():
    statements = [*acr.catalog_statements().values(), *acr.archive_statements([uid(1)]).values()]
    sql = " ".join(str(s.compile(dialect=postgresql.dialect())) for s in statements)
    for table in ("author_styles", "work_styles", "narrator_styles", " styles"):
        assert table not in sql
    assert set(acr.catalog_statements()) == {"authors", "links", "titles"}
    assert set(acr.archive_statements([uid(1)])) == {"scouted_style_tags", "scout_records", "blended_profiles"}


@pytest.mark.parametrize(
    ("name", "sql"),
    [
        (
            "records",
            "SELECT style_scout_records.author_id, style_scout_records.scouted_at, style_scout_records.attempts, "
            "style_scout_records.last_failed_at \nFROM style_scout_records \n"
            "WHERE style_scout_records.author_id IS NOT NULL",
        ),
        (
            "tags",
            "SELECT author_scouted_style_tags.author_id, author_scouted_style_tags.vocabulary_id, "
            "author_scouted_style_tags.provenance, author_scouted_style_tags.scouted_at \n"
            "FROM author_scouted_style_tags",
        ),
    ],
)
def test_style_fingerprint_reads_name_their_columns(name, sql):
    compiled = acr.style_fingerprint_statements()[name].compile(dialect=postgresql.dialect())
    assert str(compiled) == sql


@pytest.mark.parametrize(
    ("name", "columns"),
    [
        ("scouted_style_tags", ["style_vocabulary.status", "author_scouted_style_tags.provenance"]),
        ("scout_records", ["style_scout_records.research_note", "style_scout_records.search_queries"]),
        ("blended_profiles", ["author_style_tags.computed_at", "style_vocabulary.name AS tag_name"]),
    ],
)
def test_archive_reads_name_their_columns(name, columns):
    sql = str(acr.archive_statements([uid(1)])[name].compile(dialect=postgresql.dialect()))
    assert "*" not in sql
    for column in columns:
        assert column in sql


def test_the_style_archive_is_in_the_report_but_not_in_the_hash():
    plan = _sample_plan()
    plain = json.loads(_report(plan))
    plan.archive_rows = {"scout_records": [{"author_id": COMBINED, "research_note": "An invented note."}]}
    archived = json.loads(_report(plan))
    assert archived["style_archive"]["scout_records"][0]["research_note"] == "An invented note."
    assert archived["summary"]["style_archive"] == {"scout_records": 1}
    assert archived["plan_sha256"] == plain["plan_sha256"]


# --- names that differ only by spacing or punctuation inside a word (GH #285) ----------------------

VANCE_DOTTED, VANCE_PLAIN = uid(40), uid(41)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("R.T. Vance", "RT Vance"),
        ("L. J. Arden", "LJ Arden"),
        ("T. L. Greywood", "TL Greywood"),
        ("Odile K. LeMarchant", "Odile K. Le Marchant"),
    ],
)
def test_two_rows_on_one_work_that_differ_only_by_spacing_are_merged(first, second):
    """The four author-row pairs prod holds (GH #285) have these shapes. The name rules
    compare word by word, so "R.T." (two words once the periods go) never equalled "RT"."""
    cat = catalog(
        {VANCE_DOTTED: first, VANCE_PLAIN: second},
        {
            (W_BEYOND, VANCE_DOTTED, "Author"),
            (W_BEYOND, VANCE_PLAIN, "Author"),
            (W_OTHER, VANCE_DOTTED, "Author"),
            (W_OTHER, VANCE_PLAIN, "Author"),
            (W_SOLO, VANCE_PLAIN, "Author"),
        },
    )
    plan = plan_repair(cat, PlanInputs())
    # The plain spelling has more links and survives with its own name; nothing is renamed.
    assert plan.operations() == sorted(
        [
            (acr.DROP_LINK, W_BEYOND, VANCE_DOTTED, "Author"),
            (acr.DROP_LINK, W_OTHER, VANCE_DOTTED, "Author"),
            (acr.MERGE_AUTHOR, VANCE_DOTTED, VANCE_PLAIN),
            (acr.RECOMPUTE_PROFILE, VANCE_PLAIN),
        ]
    )
    [group] = plan.sections["near_duplicates"]
    assert group["survivor"]["name"] == group["survivor"]["name_after"] == second
    assert [(m["name"], m["basis"]) for m in group["merged"]] == [(first, "spacing")]
    assert plan.report_only["near_duplicate_needs_decision"] == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("R.T. Vance", "RT Vance"),
        # PR #303 review: decided by word count, the wrong spelling won these two.
        ("Cormac Mc Carthy", "Cormac McCarthy"),
        ("J. O. Walton", "Jo Walton"),
    ],
)
def test_a_tied_spacing_pair_is_left_for_the_operator(first, second):
    """PR #303 review: with equal links a spacing pair was decided by the survivor rank (more
    words, then the longer name), so "Cormac Mc Carthy" beat "Cormac McCarthy" and "J. O.
    Walton" beat "Jo Walton". Which spelling is right cannot be read off the names: a tie is
    the operator's, as for a spelling pair."""
    cat = catalog(
        {VANCE_DOTTED: first, VANCE_PLAIN: second},
        {(W_BEYOND, VANCE_DOTTED, "Author"), (W_BEYOND, VANCE_PLAIN, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())

    assert plan.operations() == []
    assert plan.sections["near_duplicates"] == []
    [entry] = plan.report_only["near_duplicate_needs_decision"]
    assert {a["name"] for a in entry["authors"]} == {first, second}
    assert entry["reason"] == "spacing or punctuation differs and the link counts tie (choose one with --survivor)"


def test_the_operator_settles_a_tied_spacing_pair_with_survivor():
    cat = catalog(
        {VANCE_DOTTED: "Cormac Mc Carthy", VANCE_PLAIN: "Cormac McCarthy"},
        {(W_BEYOND, VANCE_DOTTED, "Author"), (W_BEYOND, VANCE_PLAIN, "Author")},
    )
    plan = plan_repair(cat, PlanInputs(survivors=(VANCE_PLAIN,)))

    assert ops(plan, acr.MERGE_AUTHOR) == [(acr.MERGE_AUTHOR, VANCE_DOTTED, VANCE_PLAIN)]
    [group] = plan.sections["near_duplicates"]
    assert (group["survivor"]["name"], group["survivor"]["chosen_by"]) == ("Cormac McCarthy", "operator")
    assert [m["basis"] for m in group["merged"]] == ["spacing"]


def test_a_tied_spelling_pair_keeps_its_own_reason():
    typo = uid(14)
    cat = catalog(
        {ZEVIN: "Gabrielle Zevin", typo: "Grabrielle Zevin"},
        {(W_TOMORROW, ZEVIN, "Author"), (W_TOMORROW, typo, "Author")},
    )
    [entry] = plan_repair(cat, PlanInputs()).report_only["near_duplicate_needs_decision"]
    assert entry["reason"] == "spelling differs and the link counts tie (choose one with --survivor)"


def test_a_spacing_pair_on_different_works_is_never_merged():
    """ADR-082's structural rule stands: two rows are merged only when one work credits both."""
    cat = catalog(
        {VANCE_DOTTED: "R.T. Vance", VANCE_PLAIN: "RT Vance"},
        {(W_BEYOND, VANCE_DOTTED, "Author"), (W_OTHER, VANCE_PLAIN, "Author")},
    )
    plan = plan_repair(cat, PlanInputs())
    assert plan.operations() == []
    assert plan.sections["near_duplicates"] == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("R.T. Vance", "R.J. Vance"),  # different initials
        ("RT Vance", "RT Vance Jr."),  # a suffix
        ("Mara Ellison", "Cara Ellison"),
    ],
)
def test_names_that_do_not_fold_to_one_name_are_left_alone(first, second):
    cat = catalog(
        {VANCE_DOTTED: first, VANCE_PLAIN: second},
        {(W_BEYOND, VANCE_DOTTED, "Author"), (W_BEYOND, VANCE_PLAIN, "Author")},
    )
    assert plan_repair(cat, PlanInputs()).operations() == []


def test_the_spacing_fold_is_the_catalog_lookups(monkeypatch):
    """`two_phase._author_key`, called, not copied: the repair merges what the lookup already
    treats as one author."""
    from agentic_librarian.enrichment import two_phase

    cat = catalog(
        {VANCE_DOTTED: "R.T. Vance", VANCE_PLAIN: "RT Vance"},
        {(W_BEYOND, VANCE_DOTTED, "Author"), (W_BEYOND, VANCE_PLAIN, "Author"), (W_OTHER, VANCE_PLAIN, "Author")},
    )
    assert ops(plan_repair(cat, PlanInputs()), acr.MERGE_AUTHOR) != []
    monkeypatch.setattr(two_phase, "_author_key", lambda name: name)
    assert plan_repair(cat, PlanInputs()).operations() == []
