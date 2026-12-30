"""The trope tool's screens, trial input, command line and digest text, without a database
(GH #204, ADR-088). The run, the trial and the digest against Postgres are in
test/integration/test_trope_vocabulary_db.py."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from agentic_librarian.etl import trope_vocabulary as tool
from agentic_librarian.trope_vocab import digest, service
from agentic_librarian.trope_vocab.service import DecisionLogEntry

START = datetime(2026, 12, 7, 16, 15, tzinfo=UTC)
END = START + timedelta(days=7)


def _context(name, approved=(), *, fallback_works=0, nearest=(), genre_mood_name=False, removed=()):
    return tool.Context(
        name=name,
        description=None,
        trope_id=uuid4(),
        vector=None,
        nearest=tuple(nearest),
        approved_names=tuple(approved),
        descriptions={},
        aliases=(),
        samples=(),
        fallback_works=fallback_works,
        genre_mood_name=genre_mood_name,
        removed_names=tuple(removed),
    )


@pytest.mark.parametrize(
    ("name", "approved", "fallback", "expected"),
    [
        pytest.param(
            "Found family", ["Found Family", "Mentor Dies"], 0, ("spelling", "alias", "Found Family"), id="case"
        ),
        pytest.param(
            "Enemies-to-Lovers", ["Enemies to Lovers"], 0, ("spelling", "alias", "Enemies to Lovers"), id="hyphens"
        ),
        pytest.param("Chosen Ones", ["Chosen One"], 0, ("spelling", "alias", "Chosen One"), id="plural-s"),
        pytest.param("Romance", ["Romantic Subplot"], 2, ("fallback", "accept", None), id="genre-fallback"),
        # A spelling variant of one approved trope is that trope, even when it is a fallback too.
        pytest.param("Dark ", ["Dark"], 1, ("spelling", "alias", "Dark"), id="spelling-before-fallback"),
        # Two approved spellings: the model decides between them, with both shown.
        pytest.param("Found family", ["Found Family", "Found-Family"], 0, None, id="two-variants-go-to-the-model"),
        pytest.param("Chosen Family", ["Found Family"], 0, None, id="a-new-trope-goes-to-the-model"),
    ],
)
def test_the_structural_screens(name, approved, fallback, expected):
    screened = tool.screen(_context(name, approved, fallback_works=fallback))
    if expected is None:
        assert screened is None
    else:
        assert (screened.kind, screened.decision, screened.alias_to) == expected
        assert screened.reason and len(screened.reason) <= service.REASON_MAX
        if screened.kind == tool.FALLBACK:
            assert f"{fallback} linked work(s)" in screened.reason


def test_a_name_any_work_carries_as_a_genre_or_mood_is_approved_without_a_model_call():
    """Review of PR #229: the fallback writer links genre/mood names by exact name, so one the
    discriminator rejected would leave a later work's genre-as-trope fallback unread."""
    screened = tool.screen(_context("Cozy Mystery", ["Found Family"], genre_mood_name=True))
    assert (screened.kind, screened.decision, screened.alias_to) == ("fallback", "accept", None)
    assert screened.reason == tool.GENRE_MOOD_REASON
    # A spelling variant of an approved trope is still aliased first.
    spelled = tool.screen(_context("cozy mystery", ["Cozy Mystery"], genre_mood_name=True))
    assert (spelled.kind, spelled.alias_to) == ("spelling", "Cozy Mystery")


def test_a_spelling_of_a_word_the_owner_removed_is_rejected_not_approved_as_a_genre_word():
    """GH #377: after the owner removes "Romance", a proposal "romance" no longer has an approved spelling
    to be aliased to, and the genre screens would approve it: the removed word back under another spelling."""
    for fallback, genre_mood in ((2, False), (0, True)):
        screened = tool.screen(
            _context(
                "romance",
                ["Romantic Subplot"],
                fallback_works=fallback,
                genre_mood_name=genre_mood,
                removed=["Romance"],
            )
        )
        assert (screened.kind, screened.decision, screened.alias_to) == ("removed", "reject", None)
        assert "Romance" in screened.reason and len(screened.reason) <= service.REASON_MAX
    # An approved spelling still wins, and a name the owner did not remove is screened as before.
    assert tool.screen(_context("romance", ["Romance"], removed=["ROMANCE!"])).kind == "spelling"
    assert tool.screen(_context("Cozy Mystery", [], genre_mood_name=True, removed=["Romance"])).kind == "fallback"


def test_a_removed_name_with_no_letters_the_key_keeps_rejects_nothing():
    """Review of #390, F7: `loose_key` keeps ASCII letters only, so two names of other scripts both
    have an empty key; a removed one must not reject every such proposal."""
    assert tool.loose_key("Ωμέγα") == tool.loose_key("Τέλος") == ""
    screened = tool.screen(_context("Τέλος", [], genre_mood_name=True, removed=["Ωμέγα"]))
    assert screened.kind == "fallback"
    assert tool.screen(_context("Τέλος", [], removed=["Ωμέγα"])) is None


def test_a_proposal_is_never_its_own_spelling_match_and_its_lookups_reach_the_discriminator():
    assert tool.spelling_matches("Found Family", ["Found Family", "Found family"]) == ["Found family"]
    context = _context(
        "Found-Family", ["Found Family", "Found family", "Ragtag Crew"], nearest=[("Ragtag Crew", "x", 0.3)]
    )
    proposal = tool.to_proposal(context)
    assert [name for name, _d in proposal.approved] == ["Ragtag Crew", "Found Family", "Found family"]
    assert proposal.vocabulary_id == context.trope_id and proposal.scope == "trope"


def test_trial_input_takes_strings_objects_and_grouped_lists(tmp_path):
    path = tmp_path / "names.json"
    path.write_text(
        json.dumps({"a": ["Chosen Family", " "], "b": [{"name": "Heist Crew", "description": "A team"}, {"n": 1}]}),
        encoding="utf-8",
    )
    entries = tool.read_trial_input(path)
    assert [(e.name, e.description, e.source, e.trope_id) for e in entries] == [
        ("Chosen Family", None, "input", None),
        ("Heist Crew", "A team", "input", None),
    ]


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["trial", "--existing", "20"], ("trial", 20, False, None)),
        (["trial", "--proposed", "--estimate"], ("trial", None, True, None)),
        (["trial", "--input", "n.json"], ("trial", None, False, "n.json")),
    ],
)
def test_the_trial_takes_exactly_one_source(argv, expected):
    args = tool.build_parser().parse_args(argv)
    assert (args.command, args.existing, args.proposed, args.input and args.input.name) == expected


def test_the_trial_refuses_two_sources_and_decide_requires_a_reason():
    with pytest.raises(SystemExit):
        tool.build_parser().parse_args(["trial", "--existing", "5", "--proposed"])
    with pytest.raises(SystemExit):
        tool.build_parser().parse_args(["decide", "--name", "X", "accept"])
    args = tool.build_parser().parse_args(
        ["decide", "--name", "Found-Family", "alias", "--alias-to", "Found Family", "--reason", "Same trope."]
    )
    assert (args.name, args.decision, args.alias_to, args.reason) == (
        "Found-Family",
        "alias",
        "Found Family",
        "Same trope.",
    )


def _entry(name, decision, previous="proposed", *, alias=None, definition=None, reason="A reason.", links=2):
    decided_by = "owner" if decision == service.REMOVE or previous == "rejected" else "discriminator"
    return DecisionLogEntry(
        uuid4(),
        uuid4(),
        name,
        decision,
        decided_by,
        START + timedelta(days=1),
        reason,
        previous,
        alias,
        definition,
        links,
        None,
    )


def test_the_digest_has_a_section_per_decision_and_names_no_reader():
    entries = [
        _entry("Chosen Family", service.ACCEPT, definition="Unrelated people become a family."),
        _entry("Romance", service.ACCEPT, reason="A genre or mood fallback tag of 2 linked work(s)."),
        _entry("Found-Family", service.ALIAS, alias="Found Family", links=7),
        _entry("Plot Twist At End", service.REJECT, reason="One book's plot point."),
        _entry("Slow Burn", service.REMOVE, "approved", alias="Slow-Burn Romance"),
        _entry("Slow Burn", service.ACCEPT, "rejected"),
        _entry("Heist", service.DEFERRED, reason="no search query contained the term: x"),
        _entry("Heist", service.DEFERRED, reason="no search query contained the term: y"),
    ]
    body = digest.build_body(entries, waiting=5, start=START, end=END)
    accepted = body.split("Accepted")[1].split("\n\n")[0]
    assert (
        "- Chosen Family - Unrelated people become a family. (on 2 work(s); discriminator). Why: A reason." in accepted
    )
    assert "- Romance (on 2 work(s); discriminator). Why: A genre or mood fallback" in accepted
    assert "Slow Burn" not in accepted
    assert "- Found-Family -> Found Family (on 7 work(s); discriminator)." in body
    assert "- Plot Twist At End (discriminator). Why: One book's plot point." in body
    assert "- Slow Burn -> Slow-Burn Romance. Why: A reason." in body.split("Removed by the owner:")[1]
    assert "- Slow Burn (on 2 work(s)). Why: A reason." in body.split("Re-approved by the owner:")[1]
    assert "Not decided (2 attempt(s) on 2 trope(s)" in body
    assert "- no search query contained the term: 2" in body
    assert "Still waiting for a decision: 5 proposed trope(s)." in body
    assert "2026-12-07 16:15 UTC to 2026-12-14 16:15 UTC" in body
    assert "scripts/trope_vocabulary.py remove" in body
    assert digest.SUBJECT == "Shelfwright tropes: weekly digest"
    assert digest.SOURCE.lock_key != "style-vocabulary-digest"


def test_the_cli_output_survives_a_cp1252_console():
    """The 2026-12-14 prod trial crashed printing 'Claim → Exposure' on a Windows console."""
    import io

    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252")
    tool.utf8_output(console)
    print("The Debunker Pattern (Claim → Exposure → Resolution)", file=console)
    console.flush()
    assert raw.getvalue().decode("utf-8").strip() == "The Debunker Pattern (Claim → Exposure → Resolution)"


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_deferral_without_a_reason_is_refused_before_any_database_call(reason):
    """Review of 3f8ad48: reason=None raised TypeError (it was sliced before validation)."""
    with pytest.raises(service.DecisionError, match="a reason is required"):
        service.record_deferred(None, uuid4(), reason=reason)
