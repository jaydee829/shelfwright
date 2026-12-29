"""The sequenced evidence scout (style_vocab/pipeline.py) and its settings, with a fake scout.
No model call is made."""

from __future__ import annotations

import dataclasses
from uuid import uuid4

import pytest

from agentic_librarian.style_vocab import pipeline, prompt_store, settings
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY
from agentic_librarian.style_vocab.pipeline import (
    CLASSIFY,
    PROBE,
    RESEARCH,
    WORST_CASE_CALLS,
    WORST_CASE_GROUNDED_CALLS,
    CallCounts,
    Deadline,
    ProviderOutageError,
    ScoutFailedError,
    Subject,
    TimeBudgetExceededError,
    is_provider_outage,
    scout_subject,
)
from agentic_librarian.style_vocab.research import MissedSearch
from agentic_librarian.style_vocab.vocabulary import Entity
from test.style_fakes import NO_SEARCH_MISSES, ApiError, FakeScout


def _work(title: str = "An Invented Book") -> Subject:
    return Subject(Entity.WORK, uuid4(), title=title, authors=("Ann Author",))


def test_a_verified_subject_is_researched_classified_three_times_probed_and_filled_from_memory():
    scout = FakeScout()
    result = scout_subject(scout, _work())

    assert result.calls.by_phase == {RESEARCH: 1, CLASSIFY: 3, PROBE: 1, pipeline.MEMORY: 1}
    assert (result.calls.grounded, result.calls.total) == (1, 6)
    assert result.calls.search_queries == 2
    assert result.classify_runs_parsed == 3
    assert result.evidence.shortfall is None
    assert result.evidence.memory_gate == "passed"
    tags = {name: [(t.name, t.provenance) for t in stored] for name, stored in result.merged.tags.items() if stored}
    assert tags == {
        "pacing": [("Brisk", EVIDENCE)],
        "prose_density": [("Lean", EVIDENCE)],
        "thematic_depth": [("Moderate", EVIDENCE)],
        "humor": [("Serious", EVIDENCE)],
        "tone": [("Dark", EVIDENCE)],
        "perspective": [("First-Person", EVIDENCE)],
        "lexicon": [("Everyday", MEMORY)],
    }


def test_memory_is_asked_only_about_fields_the_evidence_left_empty_plus_perspective():
    asked = {}

    class Scout(FakeScout):
        def classify_style_from_memory(self, entity, subject, only=None, vocabulary=None):
            asked["only"] = set(only)
            return super().classify_style_from_memory(entity, subject, only)

    scout_subject(Scout(), _work())
    covered = {"pacing", "prose_density", "thematic_depth", "humor", "tone"}
    assert asked["only"].isdisjoint(covered)
    assert {"perspective", "lexicon", "style"} <= asked["only"]


@pytest.mark.parametrize(("how", "shortfall"), [("not_verified", "not verified"), ("no_search", "search did not fire")])
def test_without_evidence_nothing_is_classified_and_memory_is_not_asked(how, shortfall):
    scout = FakeScout({"An Invented Book": how})
    result = scout_subject(scout, _work())

    assert result.merged is None
    assert result.evidence.shortfall == shortfall
    assert result.evidence.memory_gate == "not_asked"
    assert scout.count("classify") == scout.count("probe") == scout.count("memory") == 0
    # The fake reports three research calls when the search never fired.
    assert result.calls.grounded == (3 if how == "no_search" else 1)
    assert result.missed_attempts == (NO_SEARCH_MISSES if how == "no_search" else ())


def test_the_missed_searches_of_a_tagged_subject_reach_the_result_too():
    """A subject tagged on its second call still reports the first call's miss."""
    missed = (MissedSearch(1, "absent", "fenced_json", 4, 0, 900),)

    class Retried(FakeScout):
        def _note(self, entity, key):
            return dataclasses.replace(super()._note(entity, key), missed_attempts=missed)

    result = scout_subject(Retried(), _work())
    assert result.merged is not None
    assert result.missed_attempts == missed
    assert scout_subject(FakeScout(), _work()).missed_attempts == ()


def test_verified_research_that_yields_no_tag_is_not_enough_evidence():
    class Empty(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            return {}

        def classify_style_from_memory(self, entity, subject, only=None, vocabulary=None):
            return {}

    result = scout_subject(Empty(), _work())
    assert result.merged is None
    assert result.evidence.shortfall == "evidence gave no tags"


def test_unparseable_classify_runs_do_not_become_tags():
    class Garbled(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            return None

        def classify_style_from_memory(self, entity, subject, only=None, vocabulary=None):
            return {}

    result = scout_subject(Garbled(), _work())
    assert result.merged is None
    assert result.evidence.shortfall == "too few classify runs parsed"
    assert result.calls.by_phase[CLASSIFY] == 3


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ApiError(429), True),
        (ApiError(500), True),
        (ApiError(503), True),
        (ApiError(401), True),
        (ApiError(403), True),
        (ApiError(400, "API key not valid"), True),
        (ApiError(400, "billing account is disabled"), True),
        (ApiError(400, "the request is malformed"), False),
        (ApiError(404), False),
        (TimeoutError("read timed out"), True),
        (ConnectionError("reset"), True),
        (ValueError("bad json"), False),
        (ProviderOutageError("wrapped"), True),
    ],
)
def test_provider_outage_classification(error, expected):
    assert is_provider_outage(error) is expected


def test_a_transport_error_is_recognised_by_its_class_name():
    class ReadTimeout(Exception):  # noqa: N818 - httpx's name is what is being recognised
        pass

    assert is_provider_outage(ReadTimeout()) is True


def test_a_research_failure_that_cannot_say_how_many_calls_it_made_counts_the_worst_case():
    """A budget must never be undercounted: a scout whose exception carries no attempt count
    is charged every research retry it could have made."""
    calls = CallCounts()
    with pytest.raises(ProviderOutageError):
        scout_subject(FakeScout({"An Invented Book": ApiError(429)}), _work(), calls=calls)
    assert (calls.grounded, calls.total) == (WORST_CASE_GROUNDED_CALLS, WORST_CASE_GROUNDED_CALLS)


def test_a_research_failure_counts_the_grounded_calls_the_scout_actually_made():
    """The search did not fire on the first call; the retry raised. Two grounded calls were
    made and paid for, and the budget must see both."""
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    class Provider:
        grounded = 0

        def generate_with_grounding(self, prompt):
            self.grounded += 1
            if self.grounded == 1:
                return GroundedAnswer("Note.\nVERIFIED: true\nSOURCES: 2\n", (), ())
            raise ApiError(503, "overloaded")

        def generate(self, prompt, grounded=True):
            raise AssertionError("no ungrounded call may follow a failed research call")

    provider = Provider()
    calls = CallCounts()
    with pytest.raises(ProviderOutageError):
        scout_subject(EvidenceStyleScout(api_key="k", llm=provider), _work(), calls=calls)
    assert provider.grounded == 2
    assert (calls.grounded, calls.total) == (2, 2)


def test_a_research_failure_that_is_not_an_outage_is_a_scout_failure():
    with pytest.raises(ScoutFailedError):
        scout_subject(FakeScout({"An Invented Book": ValueError("blocked response")}), _work())


def test_an_outage_in_a_classify_call_abandons_the_subject_instead_of_storing_a_partial_result():
    class Down(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            raise ApiError(503)

    calls = CallCounts()
    with pytest.raises(ProviderOutageError):
        scout_subject(Down(), _work(), calls=calls)
    assert calls.by_phase[CLASSIFY] == 1


def test_one_failed_classify_run_leaves_the_other_two_to_agree():
    class Flaky(FakeScout):
        seen = 0

        def classify_style_evidence(self, entity, note, vocabulary=None):
            Flaky.seen += 1
            if Flaky.seen == 1:
                raise ValueError("garbled")
            return super().classify_style_evidence(entity, note)

    result = scout_subject(Flaky(), _work())
    assert result.classify_runs_parsed == 2
    assert [t.name for t in result.merged.tags["pacing"]] == ["Brisk"]


def test_a_failed_probe_closes_the_memory_gate_and_keeps_the_evidence():
    class NoProbe(FakeScout):
        def probe_style_memory(self, entity, title=None, authors=(), name=None):
            raise ValueError("no answer")

    result = scout_subject(NoProbe(), _work())
    assert result.evidence.memory_gate == "failed"
    assert result.merged.tags["lexicon"] == []
    assert [t.name for t in result.merged.tags["pacing"]] == ["Brisk"]


def test_no_call_starts_after_the_deadline():
    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])

    class Slow(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            now[0] += 6
            return super().classify_style_evidence(entity, note)

    scout = Slow()
    calls = CallCounts()
    with pytest.raises(TimeBudgetExceededError):
        scout_subject(scout, _work(), deadline=deadline, calls=calls)
    # Two classify calls ran (0s and 6s); the third would have started at 12s.
    assert scout.count("classify") == 2
    assert calls.by_phase[CLASSIFY] == 2


def test_no_research_retry_starts_after_the_deadline():
    """Codex on #208: the search did not fire and the first research call ended past the
    deadline. The scout would have started two more paid research calls; now the deadline
    stops them, and the one call already made is counted."""
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])

    class Provider:
        grounded = 0

        def generate_with_grounding(self, prompt):
            self.grounded += 1
            now[0] += 12
            return GroundedAnswer("Note.\nVERIFIED: true\nSOURCES: 2\n", (), ())

        def generate(self, prompt, grounded=True):
            raise AssertionError("no further call may start after the deadline")

    provider = Provider()
    calls = CallCounts()
    with pytest.raises(TimeBudgetExceededError):
        scout_subject(EvidenceStyleScout(api_key="k", llm=provider), _work(), deadline=deadline, calls=calls)
    assert provider.grounded == 1
    assert (calls.grounded, calls.total) == (1, 1)


def test_a_deadline_after_a_note_with_no_findings_still_stops_the_subject_with_one_call():
    """The scout keeps its verified note instead of starting the review retry past the
    deadline; the pipeline's next guarded call then raises the time-budget error."""
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])
    nothing = "- Tense: not found\n- Pace: not found\nYEAR: 2012\nSERIES: none\nVERIFIED: true\nSOURCES: 2\n"

    class Provider:
        grounded = 0

        def generate_with_grounding(self, prompt):
            self.grounded += 1
            now[0] += 12
            return GroundedAnswer(nothing, ("q",), ("https://a",))

        def generate(self, prompt, grounded=True):
            raise AssertionError("no further call may start after the deadline")

    provider = Provider()
    calls = CallCounts()
    with pytest.raises(TimeBudgetExceededError):
        scout_subject(EvidenceStyleScout(api_key="k", llm=provider), _work(), deadline=deadline, calls=calls)
    assert provider.grounded == 1
    assert (calls.grounded, calls.total) == (1, 1)


def test_a_research_model_outage_on_the_review_retry_stops_the_subject_even_when_classify_works():
    """Separate research and classify models: the classify model answering must not hide a
    research-model outage, or a batch would store fallbacks and keep spending."""
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    nothing = "- Tense: not found\n- Pace: not found\nYEAR: 2012\nSERIES: none\nVERIFIED: true\nSOURCES: 2\n"

    class Research:
        grounded = 0

        def generate_with_grounding(self, prompt):
            self.grounded += 1
            if self.grounded == 1:
                return GroundedAnswer(nothing, ("q",), ("https://a",))
            raise ApiError(503, "research model overloaded")

    class Classify:
        calls = 0

        def generate(self, prompt, grounded=True):
            Classify.calls += 1
            return '{"pacing": "Brisk"}'

    research = Research()
    calls = CallCounts()
    scout = EvidenceStyleScout(api_key="k", llm=research, classify_llm=Classify())
    with pytest.raises(ProviderOutageError):
        scout_subject(scout, _work(), calls=calls)
    assert research.grounded == 2
    assert Classify.calls == 0
    assert (calls.grounded, calls.total) == (2, 2)


def test_the_outage_classifier_is_still_importable_from_the_pipeline():
    from agentic_librarian.style_vocab import outage

    assert pipeline.is_provider_outage is outage.is_provider_outage
    assert pipeline.ProviderOutageError is outage.ProviderOutageError


def test_worst_case_is_every_retry_every_run_the_probe_and_memory():
    assert (WORST_CASE_GROUNDED_CALLS, WORST_CASE_CALLS) == (3, 8)


@pytest.mark.parametrize(
    ("entity", "kwargs", "method"),
    [
        (Entity.AUTHOR, {"name": "Ann Author"}, "research"),
        (Entity.NARRATOR, {"name": "Ned Narrator"}, "research"),
        (Entity.EDITION, {"title": "An Invented Book", "authors": ("Ann Author",), "narrators": ("Ned Narrator",)}, ""),
    ],
)
def test_every_kind_of_subject_is_scouted(entity, kwargs, method):
    result = scout_subject(FakeScout(), Subject(entity, uuid4(), **kwargs))
    assert result.merged is not None
    assert any(result.merged.tags.values())


# --- prompt versions (ADR-079) ----------------------------------------------------------------------


def _versions(*names: str) -> dict[str, int]:
    return {name: prompt_store.load(name).version for name in names}


@pytest.mark.parametrize(
    ("entity", "kwargs", "used"),
    [
        (Entity.WORK, {"title": "A Book", "authors": ("Ann Author",)}, ("probe_work", "memory_classify")),
        (Entity.AUTHOR, {"name": "Ann Author"}, ("probe_author", "memory_classify")),
        (Entity.NARRATOR, {"name": "Ned Narrator"}, ("probe_narrator", "memory_classify")),
        # The fake's edition probe declines, so the gate fails and memory is never asked.
        (
            Entity.EDITION,
            {"title": "A Book", "authors": ("Ann Author",), "narrators": ("Ned Narrator",)},
            ("probe_edition",),
        ),
    ],
)
def test_the_evidence_names_the_version_of_every_prompt_the_scout_sent_and_no_other(entity, kwargs, used):
    result = scout_subject(FakeScout(), Subject(entity, uuid4(), **kwargs))
    research_prompt = f"research_{entity.value}"
    assert result.evidence.prompt_versions == _versions(research_prompt, "classify", *used)
    assert ("memory_classify" in used) == (result.calls.by_phase[pipeline.MEMORY] == 1)


@pytest.mark.parametrize("how", ["not_verified", "no_search"])
def test_without_evidence_only_the_research_prompt_is_recorded(how):
    result = scout_subject(FakeScout({"An Invented Book": how}), _work())
    assert result.evidence.prompt_versions == _versions("research_work")


def test_the_research_retries_the_scout_sent_are_recorded_too():
    class Retried(FakeScout):
        def research_work_style(self, title, authors, series=None, *, before_retry=None):
            note = super().research_work_style(title, authors, series, before_retry=before_retry)
            return dataclasses.replace(note, retry_prompts=("research_retry_reviews", "research_retry_search"))

    result = scout_subject(Retried(), _work())
    assert result.evidence.prompt_versions == _versions(
        "research_work",
        "research_retry_reviews",
        "research_retry_search",
        "classify",
        "probe_work",
        "memory_classify",
    )


def test_a_scout_whose_evidence_gave_no_tags_still_records_what_it_sent():
    class Empty(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            return {}

        def classify_style_from_memory(self, entity, subject, only=None, vocabulary=None):
            return {}

    result = scout_subject(Empty(), _work())
    assert result.evidence.shortfall == "evidence gave no tags"
    assert result.evidence.prompt_versions == _versions("research_work", "classify", "probe_work", "memory_classify")


# --- settings -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "mode", "tags"),
    [
        (None, "tags", True),
        ("", "tags", True),
        ("TAGS", "tags", True),
        (" off ", "off", False),
    ],
)
def test_style_scout_mode_defaults_to_tags_and_off_stops_the_scout(monkeypatch, value, mode, tags):
    if value is None:
        monkeypatch.delenv("STYLE_SCOUT_MODE", raising=False)
    else:
        monkeypatch.setenv("STYLE_SCOUT_MODE", value)
    assert settings.style_scout_mode() == mode
    assert settings.writes_tags() is tags
    assert not hasattr(settings, "writes_legacy")  # nothing writes the legacy style tables


@pytest.mark.parametrize("value", ["legacy", "both", "tgas"])
def test_a_retired_or_unknown_mode_is_refused_rather_than_guessed(monkeypatch, value):
    monkeypatch.setenv("STYLE_SCOUT_MODE", value)
    with pytest.raises(settings.StyleScoutModeError):
        settings.style_scout_mode()
    with pytest.raises(settings.StyleScoutModeError):
        settings.writes_tags()


def test_models_are_set_separately_and_fall_back_to_the_grounding_model(monkeypatch):
    for name in ("STYLE_RESEARCH_MODEL", "STYLE_CLASSIFY_MODEL", "GROUNDING_MODEL", "EXPLORER_MODEL"):
        monkeypatch.delenv(name, raising=False)
    assert (settings.research_model(), settings.classify_model()) == ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite")
    monkeypatch.setenv("GROUNDING_MODEL", "model-g")
    assert (settings.research_model(), settings.classify_model()) == ("model-g", "model-g")
    monkeypatch.setenv("STYLE_RESEARCH_MODEL", "model-r")
    monkeypatch.setenv("STYLE_CLASSIFY_MODEL", "model-c")
    assert (settings.research_model(), settings.classify_model()) == ("model-r", "model-c")


def test_intervals_are_the_specs_and_each_is_a_named_setting(monkeypatch):
    for name in (
        "STYLE_RESCOUT_THIN_RECENT_DAYS",
        "STYLE_RESCOUT_THIN_OLDER_DAYS",
        "STYLE_RESCOUT_SEARCH_FAILED_DAYS",
        "STYLE_RESCOUT_RECENT_WORK_YEARS",
    ):
        monkeypatch.delenv(name, raising=False)
    assert settings.intervals() == settings.Intervals(30, 180, 7, 1)
    monkeypatch.setenv("STYLE_RESCOUT_THIN_RECENT_DAYS", "14")
    monkeypatch.setenv("STYLE_RESCOUT_SEARCH_FAILED_DAYS", "nonsense")
    assert settings.intervals() == settings.Intervals(14, 180, 7, 1)


def test_the_scout_uses_the_research_provider_for_research_and_the_classify_provider_for_the_rest():
    from agentic_librarian.scouts.grounded_llm import GroundedAnswer
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    class Provider:
        def __init__(self):
            self.grounded, self.plain = 0, 0

        def generate_with_grounding(self, prompt):
            self.grounded += 1
            return GroundedAnswer("Note.\nYEAR: 2019\nSERIES: none\nVERIFIED: true\nSOURCES: 2\n", ("q",), ("u",))

        def generate(self, prompt, grounded=True):
            self.plain += 1
            return '{"pacing": "Brisk"}'

    research, classify = Provider(), Provider()
    scout = EvidenceStyleScout(api_key="k", llm=research, classify_llm=classify)
    note = scout.research_work_style("An Invented Book", ["Ann Author"])
    scout.classify_style_evidence(Entity.WORK, note)
    scout.probe_style_memory(Entity.WORK, "An Invented Book", ["Ann Author"])
    scout.classify_style_from_memory(Entity.WORK, '"An Invented Book" by Ann Author', ["lexicon"])

    assert (research.grounded, research.plain) == (1, 0)
    assert (classify.grounded, classify.plain) == (0, 3)


@pytest.mark.parametrize("entity", [Entity.WORK, Entity.EDITION])
def test_a_tag_may_not_name_the_books_series_though_the_title_no_longer_says_it(entity):
    """ "Fourth Wing (The Empyrean, #1)" kept "Empyrean-Focused" out by its title alone (ADR-129)."""
    labelled = Subject(entity, uuid4(), title="Fourth Wing (The Empyrean, #1)", authors=("Ann Author",))
    bare = Subject(entity, uuid4(), title="Fourth Wing", authors=("Ann Author",), series=("The Empyrean", "empyrean"))

    assert bare.known_names.tokens() == labelled.known_names.tokens() == {"fourth", "wing", "empyrean", "ann", "author"}


def test_no_prompt_is_given_the_names_of_the_books_series():
    """What the scout asks does not change with them: they only judge its answer."""
    sent = []
    scout = FakeScout()
    research = scout.research_work_style
    scout.research_work_style = lambda *args, **more: sent.append((args, more)) or research(*args, **more)

    scout_subject(scout, dataclasses.replace(_work(), series=("The Empyrean",)))

    assert "Empyrean" not in str(sent) and len(sent) == 1
