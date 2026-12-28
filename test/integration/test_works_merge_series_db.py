"""GH #300: the works merge and series links, as the operator runs it (CLAUDE.md rule 6):
the real `--merge-works` dry run, then `--merge-works-apply` with the report it wrote.

`work_series.work_id` has no ON DELETE action, so before a losing work is deleted each of its
links is moved to the survivor, dropped, or replaces the survivor's link (the stronger link is
kept; a link the operator wrote or a second source settled is never deleted for a weaker one);
two works at different positions of one series are never merged; and the apply refuses when a
link was added after the report was reviewed, when an operation flipped, or when a link's
position changed while its operation stayed the same (the token carries both links as they
were). Every stored link is compared field by field. The books are made up.

The schema before the migration is test_series_pre_migration_db.py's."""

from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import Author, Edition, ReadingHistory, ToRead, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.series import service
from agentic_librarian.series.names import HARDCOVER, OPEN_LIBRARY, OPERATOR, TITLE_LABEL

pytestmark = pytest.mark.db_integration

_spec = importlib.util.spec_from_file_location(
    "clean_catalog", Path(__file__).resolve().parents[2] / "scripts" / "clean_catalog.py"
)
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)

_ISBN = "9781039452275"


@pytest.fixture
def reports(db_url, monkeypatch, tmp_path):
    """clean_catalog.main pointed at the test database, writing its reports under tmp_path. The
    test database is on localhost, which the apply refuses as not prod: that one check is
    replaced; every other guard and the whole gate run as they are."""
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "data" / "reports"


@pytest.fixture
def manager(db_url):
    manager = DatabaseManager(db_url)
    yield manager
    manager.engine.dispose()


def _seed(manager: DatabaseManager) -> dict[str, UUID]:
    """Two copies of one made-up book that share an ISBN in two formats (an applyable
    works_same_isbn cluster; the enriched copy survives), and three series rows."""
    with manager.get_session() as session:
        author = Author(name="Mara Ellison")
        survivor = Work(title="The Salt Clock", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = Work(title="The Salt Clock")
        session.add_all([author, survivor, loser])
        session.flush()
        session.add_all(
            [
                WorkContributor(work_id=survivor.id, author_id=author.id, role="Author"),
                WorkContributor(work_id=loser.id, author_id=author.id, role="Author"),
                Edition(work_id=survivor.id, isbn_13=_ISBN, format="ebook"),
                Edition(work_id=loser.id, isbn_13=_ISBN, format="audiobook"),
            ]
        )
        ids = {"survivor": survivor.id, "loser": loser.id, "universe": uuid4(), "plot_line": uuid4(), "loose": uuid4()}
        session.execute(
            insert(service.SERIES),
            [
                {"id": ids["universe"], "name": "Lanternfall", "match_key": "lanternfall", "hardcover_series_id": 9001},
                {"id": ids["plot_line"], "name": "Lanternfall: The Clockmakers", "match_key": "lanternfall the clockmakers", "hardcover_series_id": 9002},
                {"id": ids["loose"], "name": "Tide Tales", "match_key": "tide tales", "hardcover_series_id": None},
            ],
        )  # fmt: skip
        return ids


def _link(
    manager: DatabaseManager,
    work_id: UUID,
    series_id: UUID,
    position=None,
    *,
    source=HARDCOVER,
    end=None,
    agreed_with=None,
) -> tuple:
    """Store one link (seeded directly: these tests need exact states) and return its row as
    `_snapshot` reads it, for field-by-field comparison."""
    values = {
        "work_id": work_id,
        "series_id": series_id,
        "position": None if position is None else Decimal(str(position)),
        "position_end": None if end is None else Decimal(str(end)),
        "position_text": None if position is None else (str(position) if end is None else f"{position}-{end}"),
        "is_compilation": end is not None,
        "source": source,
        "agreed_with": agreed_with,
    }
    with manager.get_session() as session:
        session.execute(insert(service.WORK_SERIES).values(**values))
    return tuple(values.values())


def _on(link: tuple, work_id: UUID) -> tuple:
    """The same link row, re-pointed at another work: every other field as it was."""
    return (work_id, *link[1:])


_TABLES = {
    "works": "SELECT id, title FROM works",
    "editions": "SELECT id, work_id, format, isbn_13 FROM editions",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "series": "SELECT id, name, match_key, alias_keys, hardcover_series_id, order_matters FROM series",
    "work_series": (
        "SELECT work_id, series_id, position, position_end, position_text, is_compilation, source, agreed_with "
        "FROM work_series"
    ),
}


def _snapshot(manager: DatabaseManager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _counts(printed: str, header: str) -> dict[str, int]:
    """The "<name> <count>" lines that follow `header` in a report or in the CLI's output."""
    lines = printed.splitlines()
    out: dict[str, int] = {}
    for line in lines[lines.index(header) + 1 :]:
        parts = line.split()
        if len(parts) != 2 or not parts[1].isdigit():
            break
        out[parts[0]] = int(parts[1])
    return out


def _dry_run(reports: Path, capsys) -> tuple[str, str, str]:
    """Run `--merge-works`; returns the report's path as the CLI printed it for the apply
    command (what the operator copies), what the CLI printed, and the report's text."""
    before = set(reports.glob("works-merge-*.txt")) if reports.exists() else set()
    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (report,) = set(reports.glob("works-merge-*.txt")) - before
    (apply_line,) = [line for line in out.splitlines() if line.startswith("apply with: ")]
    printed_path = apply_line.removeprefix("apply with: --merge-works-apply --yes --report ")
    assert Path(printed_path).resolve() == report.resolve()
    return printed_path, out, report.read_text(encoding="utf-8")


def test_links_are_moved_dropped_and_replaced_through_the_dry_run_and_the_apply(manager, reports, capsys):
    ids = _seed(manager)
    survivor, loser = ids["survivor"], ids["loser"]
    kept_own = _link(manager, survivor, ids["universe"], 8)
    _link(manager, survivor, ids["loose"], None, source=TITLE_LABEL)
    _link(manager, loser, ids["universe"], 8)  # the survivor has it at the same place: dropped
    moved = _link(manager, loser, ids["plot_line"], 1)  # the survivor is not in it: moved
    replacing = _link(manager, loser, ids["loose"], 3, source=TITLE_LABEL)  # the survivor's has no position
    seeded = _snapshot(manager)

    printed_path, out, plan = _dry_run(reports, capsys)

    # The dry run changed nothing.
    assert _snapshot(manager) == seeded
    assert _counts(plan, "summary:")["works_same_isbn"] == 1
    assert _counts(plan, "summary:")["works_conflict_blocked"] == 0
    # Each line says what happens to the loser's link, where both links came from, and so
    # which of the two survives.
    expected_lines = [
        f"    series link of work {loser} to 'Lanternfall' ({ids['universe']}) at #8 [hardcover]: drop; "
        f"{survivor} keeps its own (#8 [hardcover])",
        f"    series link of work {loser} to 'Lanternfall: The Clockmakers' ({ids['plot_line']}) at #1 [hardcover]: "
        f"move to {survivor}",
        f"    series link of work {loser} to 'Tide Tales' ({ids['loose']}) at #3 [title_label]: move to {survivor}, "
        "replacing its link (no position [title_label])",
    ]
    human = plan.split(db_.PLAN_TOKENS_START)[0].splitlines()
    for line in expected_lines:
        assert line in human, line
        assert line in out.splitlines(), line  # the terminal shows what the report does
    assert sum(1 for line in human if line.startswith("    series link of work")) == 3
    # Each work's series are listed with the work.
    assert any(line.startswith(f"      series of {survivor}: ") for line in human)
    assert any(line.startswith(f"      series of {loser}: ") for line in human)
    tokens = db_.parse_works_merge_report(plan)
    assert {token for token in tokens if "series_link" in token} == {
        f"drop_series_link:{(loser, survivor, ids['universe'])}:8|-|single|hardcover|-:8|-|single|hardcover|-",
        f"move_series_link:{(loser, survivor, ids['plot_line'])}:1|-|single|hardcover|-",
        f"replace_series_link:{(loser, survivor, ids['loose'])}:3|-|single|title_label|-:-|-|single|title_label|-",
    }

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")

    assert (applied["move_series_link"], applied["drop_series_link"], applied["replace_series_link"]) == (1, 1, 1)
    assert (applied["delete_work"], applied["repoint_edition"], applied["skipped_stale"]) == (1, 1, 0)
    after = _snapshot(manager)
    assert after["works"] == {(survivor, "The Salt Clock")}
    assert after["series"] == seeded["series"]  # no series row is created, changed or deleted
    # Every field of every link: the survivor's own row untouched, the two moved rows as the
    # loser held them (position text, compilation mark, source, who agreed), nothing else.
    assert after["work_series"] == {kept_own, _on(moved, survivor), _on(replacing, survivor)}
    assert {row[1] for row in after["editions"]} == {survivor}
    assert {row[0] for row in after["work_contributors"]} == {survivor}

    # A second dry run finds nothing left to merge.
    _path, _out, again = _dry_run(reports, capsys)
    assert _counts(again, "summary:")["works_same_isbn"] == 0
    assert db_.parse_works_merge_report(again) == set()


def test_a_cluster_of_three_works_ends_with_one_link_per_series_the_strongest(manager, reports, capsys):
    """Three copies of one book, each with links. The losers are merged in id order, which
    differs from run to run, so the assertions are on what must hold either way: the plan
    lists one operation per loser link, and the survivor ends with exactly one link to each
    series, the strongest one, every field as it was stored."""
    ids = _seed(manager)
    survivor, first = ids["survivor"], ids["loser"]
    with manager.get_session() as session:
        third = Work(title="The Salt Clock")
        session.add(third)
        session.flush()
        (author_id,) = session.execute(
            text("SELECT author_id FROM work_contributors WHERE work_id = :w"), {"w": survivor}
        ).one()
        session.add_all(
            [
                WorkContributor(work_id=third.id, author_id=author_id, role="Author"),
                Edition(work_id=third.id, isbn_13=_ISBN, format="paperback"),
            ]
        )
        second = third.id
    kept_own = _link(manager, survivor, ids["universe"], 8)
    _link(manager, first, ids["universe"], 8, source=TITLE_LABEL)  # the same place, weaker: goes
    _link(manager, first, ids["plot_line"], 1, end=3)  # Hardcover's, an omnibus 1-3
    settled = _link(manager, second, ids["plot_line"], 1, end=3, source=TITLE_LABEL, agreed_with=OPEN_LIBRARY)
    operators = _link(manager, second, ids["loose"], None, source=OPERATOR)
    seeded = _snapshot(manager)
    assert len(seeded["works"]) == 3 and len(seeded["work_series"]) == 5

    printed_path, _out, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:")["works_same_isbn"] == 1
    human = plan.split(db_.PLAN_TOKENS_START)[0].splitlines()
    link_lines = [line for line in human if line.startswith("    series link of work")]
    assert len(link_lines) == 4  # one per loser link
    link_tokens = {token for token in db_.parse_works_merge_report(plan) if "series_link" in token}
    assert len(link_tokens) == 4
    # The settled link is the one that ends on the survivor, whichever loser is merged first:
    # either it moves there and the Hardcover link is dropped, or it replaces the moved one.
    settled_signature = "1|3|compilation|title_label|open_library"
    assert any(
        token.startswith(("move_series_link:", "replace_series_link:")) and f":{settled_signature}" in token
        for token in link_tokens
    )
    assert not any(token.startswith("conflict_series_link:") for token in link_tokens)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")

    assert applied["move_series_link"] + applied["drop_series_link"] + applied["replace_series_link"] == 4
    assert (applied["delete_work"], applied["skipped_stale"]) == (2, 0)
    after = _snapshot(manager)
    assert after["works"] == {(survivor, "The Salt Clock")}
    assert after["series"] == seeded["series"]
    assert after["work_series"] == {kept_own, _on(settled, survivor), _on(operators, survivor)}
    assert {row[2] for row in after["editions"]} == {"ebook", "audiobook", "paperback"}


def test_an_operators_link_is_never_deleted_in_favour_of_a_scouts(manager, reports, capsys):
    """The survivor holds the operator's link with no position; the loser's Hardcover link has
    one. By position alone the operator's link was replaced (PR #317 review). It is kept, and
    the report shows both links so the reader sees what is given up."""
    ids = _seed(manager)
    survivor, loser = ids["survivor"], ids["loser"]
    operators = _link(manager, survivor, ids["universe"], None, source=OPERATOR)
    _link(manager, loser, ids["universe"], 3)

    printed_path, _out, plan = _dry_run(reports, capsys)

    assert (
        f"    series link of work {loser} to 'Lanternfall' ({ids['universe']}) at #3 [hardcover]: drop; "
        f"{survivor} keeps its own (no position [operator])"
    ) in plan.splitlines()
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:")["drop_series_link"] == 1
    assert _snapshot(manager)["work_series"] == {operators}


def test_two_copies_at_different_positions_of_one_series_are_listed_and_never_merged(manager, reports, capsys):
    """Series data is a safety check on every merge: positions 1 and 2 are two books, whatever
    paired them. The cluster is listed for the operator and the apply merges nothing."""
    ids = _seed(manager)
    _link(manager, ids["survivor"], ids["universe"], 1)
    _link(manager, ids["loser"], ids["universe"], 2)
    seeded = _snapshot(manager)

    printed_path, _out, plan = _dry_run(reports, capsys)

    summary = _counts(plan, "summary:")
    assert (summary["works_same_isbn"], summary["works_conflict_blocked"]) == (0, 1)
    first, second = sorted((ids["survivor"], ids["loser"]), key=str)
    positions = {ids["survivor"]: "#1", ids["loser"]: "#2"}
    assert (
        f"    CONFLICT: {first} and {second} are at different positions of the series 'Lanternfall' "
        f"({ids['universe']}): {positions[first]} / {positions[second]}. Two volumes are two books; if one link is "
        "wrong, it must be corrected before these can be merged"
    ) in plan.splitlines()
    assert db_.parse_works_merge_report(plan) == set()

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")
    assert (applied["delete_work"], applied["move_series_link"], applied["drop_series_link"]) == (0, 0, 0)
    assert _snapshot(manager) == seeded


def _a_link_is_added_to_the_loser(manager, ids) -> str:
    _link(manager, ids["loser"], ids["loose"], 2, source=TITLE_LABEL)
    return f"move_series_link:{(ids['loser'], ids['survivor'], ids['loose'])}:2|-|single|title_label|-"


def _the_survivor_gets_the_same_link(manager, ids) -> str:
    _link(manager, ids["survivor"], ids["plot_line"], 1)
    return (
        f"drop_series_link:{(ids['loser'], ids['survivor'], ids['plot_line'])}"
        ":1|-|single|hardcover|-:1|-|single|hardcover|-"
    )


def _the_losers_link_is_renumbered(manager, ids) -> str:
    """Still a move of the same link, now at #5: the operation did not change, the link did."""
    with manager.get_session() as session:
        session.execute(
            text("UPDATE work_series SET position = 5, position_text = '5' WHERE work_id = :w AND series_id = :s"),
            {"w": ids["loser"], "s": ids["plot_line"]},
        )
    return f"move_series_link:{(ids['loser'], ids['survivor'], ids['plot_line'])}:5|-|single|hardcover|-"


def _the_losers_link_changes_source(manager, ids) -> str:
    with manager.get_session() as session:
        session.execute(
            text("UPDATE work_series SET source = 'operator' WHERE work_id = :w AND series_id = :s"),
            {"w": ids["loser"], "s": ids["plot_line"]},
        )
    return f"move_series_link:{(ids['loser'], ids['survivor'], ids['plot_line'])}:1|-|single|operator|-"


@pytest.mark.parametrize(
    "change",
    [
        _a_link_is_added_to_the_loser,
        _the_survivor_gets_the_same_link,
        _the_losers_link_is_renumbered,
        _the_losers_link_changes_source,
    ],
)
def test_apply_refuses_and_changes_nothing_when_a_series_link_moved_after_the_review(manager, reports, capsys, change):
    """A link added between the dry run and the apply, a move that became a drop on the same
    link, or a link whose position or source changed under an unchanged operation: each is a
    token the reviewed report does not hold."""
    ids = _seed(manager)
    _link(manager, ids["loser"], ids["plot_line"], 1)
    printed_path, _out, plan = _dry_run(reports, capsys)
    reviewed = f"move_series_link:{(ids['loser'], ids['survivor'], ids['plot_line'])}:1|-|single|hardcover|-"
    assert reviewed in db_.parse_works_merge_report(plan)

    new_token = change(manager, ids)
    changed = _snapshot(manager)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 1
    out = capsys.readouterr().out
    assert "REFUSING --merge-works-apply" in out
    assert f"  {new_token}" in out.splitlines()
    assert _snapshot(manager) == changed  # nothing was applied: both works and every link are there
    assert len(changed["works"]) == 2


def test_a_position_conflict_that_appears_after_the_review_merges_nothing(manager, reports, capsys):
    """The fresh plan blocks the cluster, so it holds no operation at all: nothing new to
    refuse, and nothing applied."""
    ids = _seed(manager)
    _link(manager, ids["loser"], ids["universe"], 2)
    printed_path, _out, plan = _dry_run(reports, capsys)
    reviewed = db_.parse_works_merge_report(plan)
    assert f"delete_work:{ids['loser']}" in reviewed

    _link(manager, ids["survivor"], ids["universe"], 1)
    changed = _snapshot(manager)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")
    assert (applied["delete_work"], applied["move_series_link"]) == (0, 0)
    assert applied["skipped_stale"] == len(reviewed)
    assert _snapshot(manager) == changed


# --- one book under two titles (GH #300, "Slice (a): identity") ---------------------------------------------


def _seed_two_titles(manager: DatabaseManager) -> dict[str, UUID]:
    """One book stored under its two titles, each copy at number 1 of the series. The reader has read
    one copy and wants to read the other, which is what the duplicate costs them."""
    with manager.get_session() as session:
        author = Author(name="Ben Aaronovitch")
        riot = Work(title="Midnight Riot", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        rivers = Work(title="Rivers of London")
        session.add_all([author, riot, rivers])
        session.flush()
        ebook, audiobook = Edition(work_id=riot.id, format="ebook"), Edition(work_id=rivers.id, format="audiobook")
        session.add_all(
            [
                WorkContributor(work_id=riot.id, author_id=author.id, role="Author"),
                WorkContributor(work_id=rivers.id, author_id=author.id, role="Author"),
                ebook,
                audiobook,
            ]
        )
        session.flush()
        session.add_all(
            [
                ReadingHistory(edition_id=audiobook.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 5, 1)),
                ToRead(user_id=DEFAULT_USER_ID, work_id=rivers.id, source="reader", state="saved"),
            ]
        )
        ids = {"riot": riot.id, "rivers": rivers.id, "series": uuid4(), "audiobook": audiobook.id}
        session.execute(
            insert(service.SERIES).values(
                id=ids["series"], name="Rivers of London", match_key="rivers of london", hardcover_series_id=2002
            )
        )
    _link(manager, ids["riot"], ids["series"], 1)
    _link(manager, ids["rivers"], ids["series"], 1)
    return ids


def _readers_rows(manager: DatabaseManager) -> dict[str, list[tuple]]:
    with manager.engine.connect() as connection:
        return {
            "reads": [tuple(r) for r in connection.execute(text("SELECT edition_id, date_completed FROM reading_history"))],
            "wishes": [tuple(r) for r in connection.execute(text("SELECT work_id, state FROM to_read"))],
            "feed": [tuple(r) for r in connection.execute(text("SELECT work_id_a, work_id_b, source FROM detected_duplicates"))],
        }  # fmt: skip


def test_one_book_under_two_titles_is_listed_then_promoted_then_merged(manager, reports, capsys):
    """The owner's whole path. Listed: nothing is applied. Promoted: the report from before the
    promotion is refused. Then the normal dry run and apply merge the pair."""
    ids = _seed_two_titles(manager)
    riot, rivers = ids["riot"], ids["rivers"]
    seeded, readers = _snapshot(manager), _readers_rows(manager)
    first, second = sorted((riot, rivers), key=str)

    listed_path, out, plan = _dry_run(reports, capsys)

    assert {name: n for name, n in _counts(plan, "summary:").items() if n} == {"works_same_series_position": 1}
    why = (
        f"    why: {first} + {second}: works_same_series_position (both #1 of 'Rivers of London' "
        "[hardcover / hardcover]; author 'Ben Aaronovitch')"
    )
    assert why in plan.splitlines() and why in out.splitlines()
    assert db_.parse_works_merge_report(plan) == set()
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", listed_path]) == 0
    assert not any(_counts(capsys.readouterr().out, "applied:").values())
    assert (_snapshot(manager), _readers_rows(manager)) == (seeded, readers)

    assert clean_catalog.main(["--promote-pair", str(riot), str(rivers), "--yes"]) == 0
    promoted = _readers_rows(manager)
    assert promoted == {**readers, "feed": [(riot, rivers, "operator")]}
    capsys.readouterr()
    # What the owner reviewed did not hold this merge.
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", listed_path]) == 1
    assert f"  delete_work:{rivers}" in capsys.readouterr().out.splitlines()
    assert (_snapshot(manager), _readers_rows(manager)) == (seeded, promoted)

    printed_path, _out, plan = _dry_run(reports, capsys)
    assert {name: n for name, n in _counts(plan, "summary:").items() if n} == {"works_detected_duplicates": 1}
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")

    assert (applied["delete_work"], applied["drop_series_link"], applied["skipped_stale"]) == (1, 1, 0)
    after = _snapshot(manager)
    assert after["works"] == {(riot, "Midnight Riot")}
    assert {(row[1], row[2]) for row in after["editions"]} == {(riot, "ebook"), (riot, "audiobook")}
    assert after["work_series"] == {row for row in seeded["work_series"] if row[0] == riot}
    assert after["series"] == seeded["series"]
    assert _readers_rows(manager) == {
        "reads": [(ids["audiobook"], date(2024, 5, 1))],
        "wishes": [(riot, "saved")],
        "feed": [],
    }


@pytest.mark.parametrize(
    "change",
    [
        pytest.param("UPDATE work_series SET position = 1.5, position_text = '1.5'", id="novellas at a half position"),
        pytest.param("UPDATE work_series SET position_end = 3, is_compilation = true", id="omnibuses"),
        pytest.param("UPDATE work_series SET position = 2 WHERE work_id = :rivers", id="two volumes"),
        pytest.param("DELETE FROM work_series WHERE work_id = :rivers", id="one is in no series"),
        pytest.param("UPDATE work_contributors SET role = 'Narrator' WHERE work_id = :rivers", id="no shared author"),
    ],
)
def test_works_that_are_not_at_one_main_volume_are_not_listed(manager, reports, capsys, change):
    ids = _seed_two_titles(manager)
    with manager.engine.begin() as connection:
        connection.execute(text(change), {"rivers": ids["rivers"]} if ":rivers" in change else {})

    _path, _out, plan = _dry_run(reports, capsys)

    assert not any(_counts(plan, "summary:").values())
