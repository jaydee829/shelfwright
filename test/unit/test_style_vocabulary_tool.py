"""The style vocabulary tool's trial and command line (GH #72, ADR-085), without a database.

The trial is how the owner sees what the discriminator would do before any schedule runs:
it reads proposals (or legacy free-text styles, as "what if this were proposed?" inputs) from
a JSON file, screens each as a scout's value would be screened, and asks the discriminator
only about what would really become a proposal. It opens no session and writes no row.
The run, decide and remove paths are executed in test/integration/test_style_vocabulary_decisions_db.py.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest

from agentic_librarian.etl import style_vocabulary as tool
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.discriminator import Calls, Deferral, Outcome, Verdict
from agentic_librarian.style_vocab.outage import ProviderOutageError
from agentic_librarian.style_vocab.service import UnembeddedTag

REPO = Path(__file__).resolve().parents[2]
INPUTS = REPO / "test" / "data" / "style_discriminator_inputs.json"


class FakeDiscriminator:
    """Answers by name; records what it was asked."""

    def __init__(self, answers: dict | None = None):
        self.answers = answers or {}
        self.asked: list[disc.Proposal] = []

    def decide(self, proposal):
        self.asked.append(proposal)
        answer = self.answers.get(proposal.name, Verdict("reject", "Not a quality of the writing."))
        if isinstance(answer, Exception):
            raise answer
        return Outcome(proposal, answer, Calls(grounded=3, ungrounded=1, search_queries=2))


class NoSession:
    """A db_manager that fails the test if the trial opens a session."""

    def get_session(self):
        raise AssertionError("the trial must not open a database session")


def test_the_trial_reads_both_input_shapes_and_ignores_extra_keys(tmp_path):
    entries = tool.read_trial_input(INPUTS)
    assert ("book", "tone", "Cozy") in entries
    assert ("narrator", "emotional_range", "Grounded") in entries
    assert ("book", None, "tongue-in-cheek") in entries  # a legacy value: no field
    assert ("narrator", None, "dry sarcastic delivery") in entries

    exported = tmp_path / "proposed.json"
    exported.write_text(
        json.dumps([{"entity": "book", "field": "tone", "name": "Spooky", "links": 1, "samples": ["work: x"]}]),
        encoding="utf-8",
    )
    assert tool.read_trial_input(exported) == [("book", "tone", "Spooky")]


@pytest.mark.parametrize(
    ("scope", "field_name", "name", "result", "detail"),
    [
        # Legacy values that are already a tag somewhere in the vocabulary: no proposal, no call.
        ("book", None, "dark", "already_a_tag", "tone: Dark"),
        ("book", None, "fast-paced", "already_a_tag", "pacing: Fast-Paced"),
        ("book", None, "first-person", "already_a_tag", "perspective: First-Person"),
        # Paragraph-ish legacy values: the validator refuses them before any proposal exists.
        ("book", None, "cinematic, vivid, immersive", "refused_by_validator", "punctuation"),
        ("book", None, "less compassionate", "refused_by_validator", "qualifier"),
        ("book", None, "third-person shifting limited", "needs_a_field", ""),
        ("book", None, "tongue-in-cheek", "refused_by_validator", "word_count"),  # two hyphens in a word
        ("narrator", None, "standard American, minimal variation", "refused_by_validator", "punctuation"),
        ("narrator", None, "award-winning across 500+ titles", "refused_by_validator", "digits"),
        # Proposals with a field.
        ("book", "tone", "emotionally intense", "already_a_tag", "Emotionally Intense"),
        ("book", "pacing", "Glacial", "refused_by_validator", "not_in_scale"),
        ("edition", "performance_type", "Radio Play", "refused_by_validator", "closed_field"),
        ("book", "accent_dialect", "Neutral Accent", "unknown_field", ""),
    ],
)
def test_screening_settles_what_needs_no_model_call(scope, field_name, name, result, detail):
    item = tool._screen(scope, field_name, name, tool.SEED_VOCABULARY)
    assert item is not None
    assert item.result == result and detail in item.detail


@pytest.mark.parametrize(
    ("scope", "field_name", "name"),
    [("book", "tone", "Cozy"), ("book", "style", "Atmospheric"), ("narrator", "emotional_range", "Grounded")],
)
def test_a_value_that_would_be_proposed_is_left_for_the_discriminator(scope, field_name, name):
    assert tool._screen(scope, field_name, name, tool.SEED_VOCABULARY) is None


def test_the_trial_asks_only_about_real_proposals_once_each_with_the_vocabulary_context():
    entries = [
        ("book", "tone", "Cozy"),
        ("book", "tone", "cozy"),  # the same proposal in another form
        ("book", "style", "Atmospheric"),  # an approved tone tag proposed as style
        ("book", None, "dark"),
        ("book", None, "relentless"),
    ]
    fake = FakeDiscriminator({"Cozy": Verdict("accept", "Common in reviews.", definition="Comfortable and safe.")})
    items = tool.trial(entries, fake, embed=None)

    assert [p.name for p in fake.asked] == ["Cozy", "Atmospheric"]
    atmospheric = fake.asked[1]
    assert atmospheric.other_fields == ("tone",) and atmospheric.samples == ()
    assert ("Lyrical", "Musical, graceful sentences.") in atmospheric.approved
    assert [i.result for i in items] == ["accept", "duplicate", "reject", "already_a_tag", "needs_a_field"]


def test_a_legacy_field_lets_fieldless_values_be_tried():
    fake = FakeDiscriminator()
    items = tool.trial([("book", None, "relentless")], fake, embed=None, legacy_field="tone")
    assert [(p.name, p.field) for p in fake.asked] == [("Relentless", "tone")]
    assert items[0].result == "reject"


def test_estimate_makes_no_call_and_the_cap_stops_further_calls():
    entries = [("book", "tone", name) for name in ("Cozy", "Spooky", "Gothic")]
    estimated = tool.trial(entries, None, embed=None, estimate=True)
    assert [i.result for i in estimated] == ["would_discriminate"] * 3

    fake = FakeDiscriminator()
    capped = tool.trial(entries, fake, embed=None, max_grounded_calls=disc.WORST_CASE_GROUNDED_CALLS)
    assert len(fake.asked) == 1
    assert [i.result for i in capped] == ["reject", "would_discriminate", "would_discriminate"]


def test_an_outage_ends_the_trial_and_a_deferral_is_reported():
    fake = FakeDiscriminator({"Cozy": Deferral(disc.SEARCH_MISSED_TERM), "Spooky": ProviderOutageError("429")})
    items = tool.trial([("book", "tone", n) for n in ("Cozy", "Spooky", "Gothic")], fake, embed=None)
    assert [i.result for i in items] == ["deferred", "provider_outage"]


def test_embedding_distances_are_within_the_proposals_field_and_a_failed_embedding_is_not_fatal():
    def embed(text):
        return [1.0, 0.0] if text.startswith("tone: Dark") or text == "tone: Cozy" else [0.0, 1.0]

    context = tool.trial_context("book", "tone", "Cozy", tool.SEED_VOCABULARY)
    proposal = tool.to_proposal(context, embed)
    assert proposal.neighbours[0].name == "Dark" and len(proposal.neighbours) == disc.NEIGHBOURS
    tone_tags = {name for name, _definition, _stored in context.approved}
    assert {n.name for n in proposal.neighbours} <= tone_tags

    def broken(text):
        raise RuntimeError("quota")

    assert tool.to_proposal(context, broken).neighbours == ()


def test_the_trial_command_writes_its_results_and_opens_no_session(tmp_path, capsys):
    out = tmp_path / "trial.json"
    fake = FakeDiscriminator()
    code = tool.main(
        ["trial", "--input", str(INPUTS), "--no-embeddings", "--max-grounded-calls", "6", "--out", str(out)],
        db_manager=NoSession(),
        discriminator=fake,
    )
    assert code == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    assert sum(written["counts"].values()) == len(tool.read_trial_input(INPUTS))
    assert len(fake.asked) == 6 // disc.WORST_CASE_GROUNDED_CALLS  # the cap reserves the worst case
    assert "summary:" in capsys.readouterr().out


def test_the_run_parser_has_the_cap_and_the_retry_backoff():
    args = tool.build_parser().parse_args(["run"])
    assert (args.max_grounded_calls, args.retry_after_days, args.dry_run) == (50, 3, False)
    with pytest.raises(SystemExit):
        tool.build_parser().parse_args(["decide", "--scope", "book", "--field", "tone", "--name", "X", "approve"])


def test_the_trial_counts_research_calls_and_each_miss_by_its_grounding_record():
    """Prod trial 2026-12-13: 19 deferrals said "search did not fire" but not whether the
    provider sent no grounding record or an empty one. The trial now says, per attempt."""
    missed = [
        {"attempt": 1, "grounding_record": "absent"},
        {"attempt": 2, "grounding_record": "empty"},
        {"attempt": 3, "grounding_record": "absent"},
    ]
    items = [
        tool.TrialItem(
            "book",
            "tone",
            "Cozy",
            "discriminated",
            "deferred",
            evidence={"research_attempts": 3, "missed_attempts": missed},
        ),
        tool.TrialItem(
            "book",
            "tone",
            "Gothic",
            "discriminated",
            "reject",
            evidence={"research_attempts": 2, "missed_attempts": missed[:1]},
        ),
        tool.TrialItem("book", None, "dark", "screened", "already_a_tag"),
    ]
    assert tool.search_summary(items) == {
        "research_calls": 5,
        "fired": 1,
        "missed": {"absent": 3, "empty": 1, "unreported": 0},
    }


# --- the owner's accept embeds the tag (prod gap of 2026-12-14) -----------------------------------------------
# The decision's database side is executed in test_style_vocabulary_decisions_db.py; these pin
# the order (decide commits, THEN embed with no session open) and approve-and-warn.

COZY_ID = UUID(int=11)


class _CountingManager:
    def __init__(self):
        self.open_sessions = 0
        self.commits = 0

    @contextmanager
    def get_session(self):
        self.open_sessions += 1
        try:
            yield object()
            self.commits += 1
        finally:
            self.open_sessions -= 1


@pytest.fixture
def owner_accept(monkeypatch):
    """`service` faked around one proposed tag, Cozy; `state` records the calls."""
    manager = _CountingManager()
    state = {"decide_kwargs": None, "stored": [], "embedded_with": []}
    row = service.VocabularyTagRow(COZY_ID, "book", "tone", "tags", "Cozy", None, "proposed", None, None)
    monkeypatch.setattr(service, "find_tag", lambda session, scope, field_name, name: row)

    def decide(session, vocabulary_id, decision, **kwargs):
        state["decide_kwargs"] = kwargs
        state["commits_before_decide"] = manager.commits
        return service.DecisionResult(vocabulary_id, decision, "approved")

    def pending(session, scope=None, ids=None):
        assert ids == [COZY_ID]
        if state["stored"]:
            return []
        return [UnembeddedTag(COZY_ID, "book", "tone", "Cozy", "Comfortable, safe and gentle.")]

    def store(session, vectors):
        state["stored"].append(dict(vectors))
        return len(vectors)

    monkeypatch.setattr(service, "decide", decide)
    monkeypatch.setattr(service, "tags_without_embedding", pending)
    monkeypatch.setattr(service, "store_tag_embeddings", store)
    return manager, state


ACCEPT_COZY = ["decide", "--scope", "book", "--field", "tone", "--name", "cozy", "accept"]
ACCEPT_COZY += ["--definition", "Comfortable, safe and gentle.", "--reason", "In common use."]


def test_an_owner_accept_embeds_the_stored_row_after_the_decision_commits(owner_accept, capsys):
    manager, state = owner_accept

    def embed(text):
        state["embedded_with"].append((text, manager.open_sessions, manager.commits))
        return [0.5] * 3

    assert tool.main(ACCEPT_COZY, db_manager=manager, embed=embed) == 0

    assert "embedding" not in state["decide_kwargs"]  # the service never embeds
    assert state["decide_kwargs"]["decided_by"] == service.OWNER
    # Embedded once, from the stored row, with no session open, after the decision committed.
    ((text, open_sessions, commits),) = state["embedded_with"]
    assert text == "tone: Cozy — Comfortable, safe and gentle."
    assert open_sessions == 0 and commits > state["commits_before_decide"]
    assert state["stored"] == [{COZY_ID: [0.5] * 3}]
    out = capsys.readouterr().out
    assert "accept: now approved" in out and "embedding stored" in out and "WARNING" not in out


def test_an_owner_accept_whose_embedding_fails_stands_and_warns(owner_accept, capsys):
    manager, state = owner_accept

    def embed(text):
        raise RuntimeError("quota exhausted")

    assert tool.main(ACCEPT_COZY, db_manager=manager, embed=embed) == 0

    assert state["decide_kwargs"] is not None and state["stored"] == []
    out = capsys.readouterr().out
    assert "accept: now approved" in out
    assert "WARNING: 1 approved tag(s) still have no embedding (RuntimeError: quota exhausted): book/tone: Cozy" in out
    assert "python scripts/embed_style_vocabulary.py --apply" in out


def test_an_owner_accept_that_cannot_read_the_tag_back_warns_instead_of_claiming_it_is_embedded(
    owner_accept, capsys, monkeypatch
):
    manager, _state = owner_accept

    def boom(session, scope=None, ids=None):
        raise RuntimeError("connection reset")

    monkeypatch.setattr(service, "tags_without_embedding", boom)

    assert tool.main(ACCEPT_COZY, db_manager=manager, embed=lambda text: pytest.fail("must not embed")) == 0

    out = capsys.readouterr().out
    assert "WARNING: 1 approved tag(s) still have no embedding (RuntimeError: connection reset): book/tone: Cozy" in out
    assert "already stored" not in out


def test_an_owner_reject_makes_no_embedding_call(owner_accept, capsys, monkeypatch):
    manager, state = owner_accept
    monkeypatch.setattr(
        service,
        "decide",
        lambda session, vocabulary_id, decision, **kwargs: service.DecisionResult(vocabulary_id, decision, "rejected"),
    )
    args = ["decide", "--scope", "book", "--field", "tone", "--name", "cozy", "reject", "--reason", "Vague."]

    assert tool.main(args, db_manager=manager, embed=lambda text: pytest.fail("must not embed")) == 0
    assert "embedding" not in capsys.readouterr().out
