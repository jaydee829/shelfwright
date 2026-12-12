"""Report maths for the two-step style trial, driven by a scripted fake scout. No API calls."""

import json
import re
from datetime import UTC, datetime

import pytest

from agentic_librarian.api.analysis_style import ANCHORS
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts import utils as scout_utils
from agentic_librarian.style_vocab import derive, merge, trial
from agentic_librarian.style_vocab.memory import parse_memory_probe
from agentic_librarian.style_vocab.research import IdentityFacts, ResearchNote
from agentic_librarian.style_vocab.scout import EvidenceStyleScout
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity

SAMPLE = {
    "sample_summary": {"note": "extra keys are ignored"},
    "works": [
        {
            "title": "Alpha",
            "authors": ["Ann Author"],
            "series": "Greek Letters",
            "narrators": ["Nia Narrator"],
            "genre": "fantasy",
            "current_styles": {"pacing": "brisk; darker than baseline", "genre": "fantasy"},
        },
        {"title": "Beta", "authors": ["Ann Author", "Bo Writer"], "narrators": [], "current_styles": {}},
        {"title": "Gamma", "authors": ["Ann Author"], "current_styles": {"pacing": "slow"}},
        {"title": "Delta", "authors": ["Bo Writer"], "current_styles": {}},
        # Added by hand, as a new release would be: title and authors only.
        {"title": "Epsilon", "authors": ["New Writer"]},
    ],
    "authors": [{"name": "ann author", "current_styles": {"tone": "wry"}}, {"name": "Solo Scribe"}],
    "narrators": [{"name": "Nia Narrator", "current_styles": {"pacing": "steady"}}],
}


_WORK_FACTS = IdentityFacts(year=2020, series=None, series_stated=True)
_AUTHOR_FACTS = IdentityFacts(titles=(("Alpha", 2020), ("Beta", 2021), ("Gamma", 2019)))


def _good(text: str, facts: IdentityFacts = _WORK_FACTS) -> ResearchNote:
    return ResearchNote(text, True, 3, ("q1", "q2"), 2, facts)


# Research answers per (entity, key): first note, then the repeat-research note.
RESEARCH = {
    ("work", "Alpha"): [_good("work:Alpha"), _good("work:Alpha#2")],
    ("work", "Beta"): [_good("work:Beta"), ResearchNote("work:Beta#2", False, 1, ("q",), 1)],
    ("work", "Gamma"): [_good("work:Gamma")],
    ("work", "Delta"): [_good("work:Delta")],
    # A confident answer from memory: the model claims sources but no search ran.
    ("work", "Epsilon"): [ResearchNote("work:Epsilon", True, 5, (), 0)],
    ("edition", "Alpha (audiobook)"): [_good("edition:Alpha")],
    ("author", "ann author"): [_good("author:ann", _AUTHOR_FACTS)],
    ("author", "Solo Scribe"): [RuntimeError("quota")],
    ("narrator", "Nia Narrator"): [ResearchNote("narrator:Nia", False, 1, ("q",), 1)],
}

# Classification answers per research-note text, one per run.
CLASSIFY = {
    "work:Alpha": [
        {"pacing": "Brisk", "humor": "Serious", "tone": ["Dark", "Grim"], "genre": "Fantasy"},
        {"pacing": "fast paced", "humor": "Serious", "tone": ["Dark"]},
        {"pacing": "Brisk", "humor": "Serious", "tone": ["Dark", "Hopeful"]},
    ],
    "work:Alpha#2": [{"pacing": "Brisk", "tone": ["Dark"]}],
    "work:Beta": [{"pacing": "Brisk", "tone": ["Dark", "Quietly Menacing"]}] * 3,
    "work:Gamma": [
        {"pacing": "Slow-Burn", "tone": ["Hopeful"], "humor": "none (not a comedy)"},
        None,
        {"pacing": "Slow-Burn", "tone": ["Hopeful", "Earnest"]},
    ],
    "work:Delta": [
        RuntimeError("boom"),
        {"pacing": "Measured", "tone": ["Quietly Menacing"]},
        {"pacing": "Measured", "tone": []},
    ],
    "edition:Alpha": [
        {"production_quality": "Clean Audio", "performance_type": ["Solo Narration"]},
        {"production_quality": "Studio Polish", "performance_type": ["Solo Narration"]},
        {"production_quality": "Clean Audio", "performance_type": ["Solo Narration", "Sound Design"]},
    ],
    "author:ann": [{"pacing": "Slow-Burn", "tone": ["Cynical", "Gritty"]}] * 3,
}


# What the model says, unsearched, about each subject's identity.
PROBES = {
    ("work", "Alpha"): parse_memory_probe("KNOWN: true\nYEAR: 2020\nSERIES: none\nDETAIL: a lighthouse keeper"),
    # Declines, as the model did for the new releases in round two.
    ("work", "Beta"): parse_memory_probe("KNOWN: false"),
    # Knows of a book by that name but gets the year wrong.
    ("work", "Gamma"): parse_memory_probe("KNOWN: true\nYEAR: 2015\nSERIES: none"),
    ("work", "Delta"): RuntimeError("probe quota"),
    ("edition", "Alpha"): parse_memory_probe("KNOWN: true\nNARRATORS: Nia Narrator"),
    ("author", "ann author"): parse_memory_probe("KNOWN: true\nKNOWN_WORKS: Alpha (2020); Beta (2021)"),
}

# What the model tags from memory, per subject line, when the gate passes.
MEMORY = {
    '"Alpha" by Ann Author': {
        "pacing": "Fast-Paced",
        "humor": "Serious",
        "tone": ["Dark"],
        "lexicon": "Plain",
        "perspective": ["First-Person"],
        "dialogue_style": ["Terse"],
    },
    'the audiobook of "Alpha" by Ann Author, narrated by Nia Narrator': {
        "production_quality": "Studio Polish",
        "performance_type": ["Full Cast"],
    },
    "ann author": {"pacing": "Slow-Burn", "lexicon": "Plain"},
}


class FakeScout:
    """Answers from the scripts above and records every call. Run with workers=1."""

    def __init__(self):
        self.research_calls: list[tuple[str, str]] = []
        self.classify_calls: list[tuple[str, str]] = []
        self.probe_calls: list[tuple[str, str]] = []
        self.memory_calls: list[tuple[str, str, object]] = []
        self._research_seen: dict[tuple[str, str], int] = {}
        self._classify_seen: dict[str, int] = {}

    def _research(self, entity: str, key: str) -> ResearchNote:
        self.research_calls.append((entity, key))
        index = self._research_seen.get((entity, key), 0)
        self._research_seen[(entity, key)] = index + 1
        answer = RESEARCH[(entity, key)][index]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def research_work_style(self, title, authors, series=None):
        return self._research("work", title)

    def research_author_style(self, name):
        return self._research("author", name)

    def research_narrator_style(self, name):
        return self._research("narrator", name)

    def research_edition_style(self, title, authors, narrators):
        return self._research("edition", f"{title} (audiobook)")

    def classify_style_evidence(self, entity, note):
        self.classify_calls.append((entity.value, note.text))
        index = self._classify_seen.get(note.text, 0)
        self._classify_seen[note.text] = index + 1
        answer = CLASSIFY[note.text][index]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def probe_style_memory(self, entity, title=None, authors=(), name=None):
        key = (entity.value, title or name)
        self.probe_calls.append(key)
        answer = PROBES[key]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def classify_style_from_memory(self, entity, subject, only=None):
        self.memory_calls.append((entity.value, subject, only))
        return MEMORY[subject]


FakeScout.__doc__ = "Answers from the scripts above and records every call. Run with workers=1."


@pytest.fixture(scope="module")
def items():
    return trial.load_items(SAMPLE)


@pytest.fixture(scope="module")
def results(items):
    return trial.run_trial(items, FakeScout(), runs=3, repeat_research=2, workers=1)


@pytest.fixture(scope="module")
def records(results):
    return trial.classification_records(results)


def _by_key(results):
    return {(r.item.entity.value, r.item.key): r for r in results}


# --- input ---


def test_load_items_builds_work_edition_author_and_narrator_items(items):
    assert [(i.entity, i.key) for i in items] == [
        (Entity.WORK, "Alpha"),
        (Entity.EDITION, "Alpha (audiobook)"),
        (Entity.WORK, "Beta"),
        (Entity.WORK, "Gamma"),
        (Entity.WORK, "Delta"),
        (Entity.WORK, "Epsilon"),
        (Entity.AUTHOR, "ann author"),
        (Entity.AUTHOR, "Solo Scribe"),
        (Entity.NARRATOR, "Nia Narrator"),
    ]
    alpha = items[0]
    assert alpha.genre == "fantasy"
    assert alpha.known_names.title == "Alpha"
    assert alpha.known_names.series == "Greek Letters"
    assert alpha.known_names.authors == ("Ann Author",)
    assert alpha.known_names.narrators == ("Nia Narrator",)
    assert items[6].known_names.authors == ("ann author",)
    assert items[8].known_names.narrators == ("Nia Narrator",)
    # The hand-added work needs nothing but a title and authors.
    assert items[5].current_styles == {}
    assert items[5].genre is None


def test_limit_caps_each_section_separately():
    limited = trial.load_items(SAMPLE, limit=1)
    assert [(i.entity, i.key) for i in limited] == [
        (Entity.WORK, "Alpha"),
        (Entity.EDITION, "Alpha (audiobook)"),
        (Entity.AUTHOR, "ann author"),
        (Entity.NARRATOR, "Nia Narrator"),
    ]


def test_two_books_with_one_title_get_distinct_keys():
    data = {"works": [{"title": "Relentless", "authors": ["A One"]}, {"title": "Relentless", "authors": ["B Two"]}]}
    loaded = trial.load_items(data)
    assert [i.key for i in loaded] == ["Relentless [A One]", "Relentless [B Two]"]
    assert [i.title for i in loaded] == ["Relentless", "Relentless"]


def test_an_exact_duplicate_work_is_refused():
    data = {"works": [{"title": "Relentless", "authors": ["A One"]}, {"title": "Relentless", "authors": ["A One"]}]}
    with pytest.raises(ValueError, match="share the title and authors"):
        trial.load_items(data)


@pytest.mark.parametrize(
    "bad",
    [[], {"works": {}}, {"works": [{"authors": ["x"]}]}, {"authors": [{"nom": "x"}]}, {"works": ["Alpha"]}],
)
def test_malformed_input_is_refused(bad):
    with pytest.raises(ValueError, match="input must be|needs a"):
        trial.load_items(bad)


# --- running: research once, classify N times, never classify without evidence ---


def test_each_item_is_researched_once_and_the_one_note_classified_three_times(items):
    scout = FakeScout()
    trial.run_trial(items, scout, runs=3, repeat_research=0, workers=1)
    assert scout.research_calls == [(i.entity.value, i.key) for i in items]
    assert scout.classify_calls == [
        *[("work", "work:Alpha")] * 3,
        *[("edition", "edition:Alpha")] * 3,
        *[("work", "work:Beta")] * 3,
        *[("work", "work:Gamma")] * 3,
        *[("work", "work:Delta")] * 3,
        *[("author", "author:ann")] * 3,
    ]
    # Memory is probed only for items with verified research, and classified only where the gate passed.
    assert scout.probe_calls == [
        ("work", "Alpha"),
        ("edition", "Alpha"),
        ("work", "Beta"),
        ("work", "Gamma"),
        ("work", "Delta"),
        ("author", "ann author"),
    ]
    assert scout.memory_calls == [
        ("work", '"Alpha" by Ann Author', None),
        ("edition", 'the audiobook of "Alpha" by Ann Author, narrated by Nia Narrator', None),
        ("author", "ann author", None),
    ]


def test_an_item_without_evidence_is_never_classified(results):
    by_key = _by_key(results)
    epsilon = by_key[("work", "Epsilon")]
    assert epsilon.runs == []
    assert epsilon.shortfall == "search did not fire"
    assert by_key[("narrator", "Nia Narrator")].runs == []
    assert by_key[("narrator", "Nia Narrator")].shortfall == "not verified"
    solo = by_key[("author", "Solo Scribe")]
    assert solo.note is None
    assert solo.research_error == "RuntimeError: quota"
    assert solo.shortfall == "research call failed"
    assert solo.runs == []


def test_repeat_research_covers_only_the_first_n_works(results):
    by_key = _by_key(results)
    assert [key for key, r in by_key.items() if r.repeat_note is not None] == [("work", "Alpha"), ("work", "Beta")]
    assert by_key[("work", "Alpha")].repeat_run.validation.accepted["tone"] == ["Dark"]
    # The second note for Beta was not verified, so it was not classified.
    assert by_key[("work", "Beta")].repeat_run is None


def test_a_failed_classification_is_recorded_and_does_not_stop_the_item(results):
    delta = _by_key(results)[("work", "Delta")].runs
    assert delta[0].error == "RuntimeError: boom"
    assert not delta[0].parsed
    assert delta[1].validation.accepted["pacing"] == ["Measured"]
    assert [r.run for r in delta] == [1, 2, 3]


# --- report maths ---


def test_evidence_summary(results):
    evidence = trial.evidence_summary(results)
    assert evidence["work"] == {
        "items": 5,
        "research_errors": 0,
        "search_fired": 4,
        "search_not_fired": 1,
        "search_unknown": 0,
        "verified": 5,
        "enough_evidence": 4,
        "not_enough_evidence": 1,
        "reasons": {"search did not fire": 1},
        "mean_sources": 1.6,
        "mean_queries": 1.6,
    }
    assert evidence["author"]["research_errors"] == 1
    assert evidence["author"]["reasons"] == {"research call failed": 1}
    assert evidence["narrator"]["reasons"] == {"not verified": 1}
    assert evidence["narrator"]["verified"] == 0
    assert evidence["edition"]["enough_evidence"] == 1
    assert evidence["all"]["items"] == 9
    assert evidence["all"]["enough_evidence"] == 6
    assert evidence["all"]["not_enough_evidence"] == 3


def test_search_unknown_is_counted_apart_from_did_not_fire():
    item = trial.TrialItem(Entity.WORK, "X", title="X")
    unknown = trial.ItemResult(item, ResearchNote("n", True, 2, None, None))
    evidence = trial.evidence_summary([unknown])
    assert evidence["work"]["search_unknown"] == 1
    assert evidence["work"]["search_not_fired"] == 0
    assert evidence["work"]["enough_evidence"] == 1
    assert evidence["work"]["mean_queries"] is None


def test_call_rates_cover_classification_calls_only(records):
    rates = trial.call_rates(records)
    # Not valid: Alpha run 1 (genre key), Gamma run 1 (bad humor), Gamma run 2 (None), Delta run 1 (error).
    assert rates["work"] == {
        "calls": 12,
        "errors": 1,
        "parsed": 10,
        "schema_valid": 8,
        "parse_rate": pytest.approx(10 / 12),
        "schema_valid_rate": pytest.approx(8 / 12),
        "normalised_values": 1,
    }
    assert rates["edition"]["schema_valid_rate"] == 1.0
    assert rates["author"]["schema_valid"] == 3
    assert "narrator" not in rates
    assert rates["all"]["calls"] == 18
    assert rates["all"]["parsed"] == 16
    assert rates["all"]["schema_valid"] == 14


def test_a_normalised_value_is_accepted_and_is_not_a_rejection(results):
    run_two = _by_key(results)[("work", "Alpha")].runs[1]
    assert run_two.validation.accepted["pacing"] == ["Fast-Paced"]
    assert run_two.validation.normalised == [("pacing", "fast paced", "Fast-Paced")]
    assert run_two.schema_valid


def test_rejection_counts_by_rule_and_field(records):
    counts = trial.rejection_counts(records)
    assert counts["by_rule"] == {"not_an_object": 2, "unknown_field": 1, "parentheses": 1}
    assert counts["by_field"] == {
        "work:(whole response)": {"not_an_object": 2},
        "work:genre": {"unknown_field": 1},
        "work:humor": {"parentheses": 1},
    }


def test_empty_field_rates_are_over_parsed_answers(records):
    empty = trial.empty_field_rates(records)
    assert empty["work:pacing"] == {"empty": 0, "answers": 10, "rate": 0.0}
    assert empty["work:humor"] == {"empty": 7, "answers": 10, "rate": 0.7}
    assert empty["work:tone"] == {"empty": 1, "answers": 10, "rate": 0.1}
    assert empty["work:style"]["rate"] == 1.0
    assert empty["author:pacing"] == {"empty": 0, "answers": 3, "rate": 0.0}
    assert empty["edition:performance_type"]["rate"] == 0.0
    assert empty["narrator:pacing"] == {"empty": 0, "answers": 0, "rate": None}


def test_proposed_tags_count_distinct_items_not_runs(records):
    assert trial.proposed_tag_counts(records) == [
        {"field": "work:tone", "tag": "Quietly Menacing", "items": 2, "suggested_by": ["Beta", "Delta"]}
    ]


def test_tag_spread(records):
    spread = trial.tag_spread(records)
    pacing = spread["work:pacing"]
    assert pacing["counts"] == {"Slow-Burn": 2, "Measured": 2, "Brisk": 5, "Fast-Paced": 1}
    assert pacing["unused"] == []
    assert pacing["top_tag"] == "Brisk"
    assert pacing["top_share"] == 0.5
    assert pacing["dominated"] is False
    tone = spread["work:tone"]
    assert tone["counts"]["Dark"] == 6
    assert tone["counts"]["Hopeful"] == 3
    # Exactly at the threshold is not "more than".
    assert tone["top_share"] == 0.6
    assert tone["dominated"] is False
    assert "Quietly Menacing" not in tone["counts"]
    assert "Elegiac" in tone["unused"]
    casting = spread["edition:performance_type"]
    assert casting["top_tag"] == "Solo Narration"
    assert casting["top_share"] == 1.0
    assert casting["dominated"] is True
    assert spread["work:style"]["top_tag"] is None
    assert spread["work:style"]["top_share"] == 0.0


def test_run_agreement_across_three_runs(results):
    agreement = trial.run_agreement(results)
    # Alpha and Beta have three parsed runs; Gamma and Delta each lost one and have two.
    assert agreement["work:pacing"] == {
        "items": 4,
        "exact_rate": 0.75,
        "mean_jaccard": 0.75,
        "mean_step_distance": 0.25,
    }
    # Pairwise overlaps: Alpha 1/2, 1/3, 1/2; Beta 1, 1, 1; Gamma 1/2; Delta 0.
    assert agreement["work:tone"] == {
        "items": 4,
        "exact_rate": 0.25,
        "mean_jaccard": pytest.approx((0.5 + 1 / 3 + 0.5 + 3 + 0.5 + 0) / 8),
        "mean_step_distance": None,
    }
    # Never answered: the runs agree on emptiness, and there is no overlap to average.
    assert agreement["work:style"] == {"items": 4, "exact_rate": 1.0, "mean_jaccard": None, "mean_step_distance": None}
    assert agreement["edition:production_quality"]["exact_rate"] == 0.0
    assert agreement["edition:production_quality"]["mean_step_distance"] == pytest.approx(2 / 3)
    assert agreement["author:tone"]["mean_jaccard"] == 1.0
    assert agreement["narrator:pacing"]["items"] == 0


@pytest.mark.parametrize(
    ("tag_sets", "expected"),
    [
        (
            [["Dark", "Grim"], ["Dark"], ["Dark", "Hopeful"]],
            {"and": ["Dark"], "majority": ["Dark"], "or": ["Dark", "Grim", "Hopeful"]},
        ),
        (
            [["Dark", "Grim"], ["Grim"], ["Dark", "Grim"]],
            {"and": ["Grim"], "majority": ["Dark", "Grim"], "or": ["Dark", "Grim"]},
        ),
        # With two runs a majority needs both.
        (
            [["Hopeful"], ["Hopeful", "Earnest"]],
            {"and": ["Hopeful"], "majority": ["Hopeful"], "or": ["Hopeful", "Earnest"]},
        ),
        ([["Dark"], []], {"and": [], "majority": [], "or": ["Dark"]}),
        ([[], [], []], {"and": [], "majority": [], "or": []}),
        # A tag repeated inside one run counts once.
        ([["Dark", "Dark"], ["Grim"], ["Grim"]], {"and": [], "majority": ["Grim"], "or": ["Dark", "Grim"]}),
    ],
)
def test_consensus_sets(tag_sets, expected):
    assert trial.consensus_sets(tag_sets) == expected


def test_consensus_report_shows_what_each_rule_keeps_with_examples(results):
    consensus = trial.consensus_report(results)
    assert "work:pacing" not in consensus  # scales are not merged
    tone = consensus["work:tone"]
    assert tone["items"] == 4
    assert tone["max_tags"] == 3
    assert tone["differing_items"] == 3
    assert tone["rules"] == {
        "and": {"mean_tags": 1.0, "empty_rate": 0.25, "over_max": 0},
        "majority": {"mean_tags": 1.0, "empty_rate": 0.25, "over_max": 0},
        "or": {"mean_tags": 2.0, "empty_rate": 0.0, "over_max": 0},
    }
    assert tone["examples"] == [
        {"item": "Alpha", "runs": 3, "and": ["Dark"], "majority": ["Dark"], "or": ["Dark", "Grim", "Hopeful"]},
        {"item": "Gamma", "runs": 2, "and": ["Hopeful"], "majority": ["Hopeful"], "or": ["Hopeful", "Earnest"]},
        {"item": "Delta", "runs": 2, "and": [], "majority": [], "or": ["Quietly Menacing"]},
    ]
    casting = consensus["edition:performance_type"]
    assert casting["rules"]["and"]["mean_tags"] == 1.0
    assert casting["rules"]["or"]["mean_tags"] == 2.0


def test_consensus_counts_items_where_or_exceeds_the_field_maximum():
    item = trial.TrialItem(Entity.WORK, "X", title="X")
    answers = [{"humor_style": ["Dry", "Witty"]}, {"humor_style": ["Dry", "Snarky"]}]
    runs = [
        trial.CallRecord(Entity.WORK, "X", n, raw, trial.validate_scout_output(raw, Entity.WORK))
        for n, raw in enumerate(answers, start=1)
    ]
    consensus = trial.consensus_report([trial.ItemResult(item, _good("n"), None, runs)])
    assert consensus["work:humor_style"]["rules"]["or"] == {"mean_tags": 3.0, "empty_rate": 0.0, "over_max": 1}
    assert consensus["work:humor_style"]["rules"]["and"]["over_max"] == 0


def test_research_repeat_agreement(results):
    repeat = trial.research_repeat_agreement(results)
    assert repeat["items_repeated"] == 2
    assert repeat["repeat_failed"] == 0
    # Beta's second note lacked evidence: nothing to compare, and its verdict flipped.
    assert repeat["items_compared"] == 1
    assert repeat["verdict_changed"] == 1
    assert repeat["fields"]["work:pacing"] == {"items": 1, "exact_rate": 1.0, "mean_jaccard": 1.0}
    assert repeat["fields"]["work:tone"] == {"items": 1, "exact_rate": 0.0, "mean_jaccard": 0.5}
    assert "author:pacing" not in repeat["fields"]


def test_a_failed_repeat_research_is_recorded_and_told_apart_from_not_requested():
    class FailsSecondTime(FakeScout):
        def research_work_style(self, title, authors, series=None):
            if ("work", title) in self.research_calls:
                self.research_calls.append(("work", title))
                raise RuntimeError("quota on repeat")
            return super().research_work_style(title, authors, series)

    loaded = trial.load_items({"works": [SAMPLE["works"][2], SAMPLE["works"][3]]})
    out = trial.run_trial(loaded, FailsSecondTime(), runs=3, repeat_research=1, workers=1)
    gamma, delta = out
    assert gamma.repeat_note is None
    assert gamma.repeat_error == "RuntimeError: quota on repeat"
    assert gamma.repeat_run is None
    assert len(gamma.runs) == 3  # the first note's runs are untouched
    assert delta.repeat_error is None  # not requested
    repeat = trial.research_repeat_agreement(out)
    assert repeat["repeat_failed"] == 1
    assert repeat["items_repeated"] == 0
    report = trial.build_report(out, runs=3)
    assert report["items"][0]["repeat_research_error"] == "RuntimeError: quota on repeat"
    assert report["items"][1]["repeat_research_error"] is None
    assert "Second research calls that failed: 1." in trial.render_markdown(report)


# --- author profiles ---


@pytest.mark.parametrize(
    ("positions", "expected"),
    [([2], 2), ([0, 3], 0), ([3, 0, 2], 2), ([0, 1, 2, 3], 1), ([3, 3, 0, 0], 0), ([1, 1, 2, 3, 3], 2)],
)
def test_lower_median_takes_the_lower_middle_on_an_even_count(positions, expected):
    assert derive.lower_median(positions) == expected


def test_lower_median_of_nothing_is_an_error():
    with pytest.raises(ValueError, match="no values"):
        derive.lower_median([])


_FAST_DARK = {"pacing": ["Fast-Paced"], "tone": ["Dark"]}
_SLOW_HOPEFUL = {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]}


@pytest.mark.parametrize(
    ("n_works", "expected_pacing", "expected_tone"),
    [
        # Works are all Fast-Paced + Dark; the scouted view is Slow-Burn + Hopeful, worth two works.
        (0, ["Slow-Burn"], ["Hopeful"]),
        (1, ["Slow-Burn"], ["Hopeful"]),
        # Two against two: the lower middle keeps the scouted pace; both tags reach a half share.
        (2, ["Slow-Burn"], ["Dark", "Hopeful"]),
        (3, ["Fast-Paced"], ["Dark"]),
        (6, ["Fast-Paced"], ["Dark"]),
    ],
)
def test_blend_moves_from_the_scouted_view_to_the_works_without_a_cliff(n_works, expected_pacing, expected_tone):
    profile = derive.blend_author_profile([_FAST_DARK] * n_works, _SLOW_HOPEFUL)
    assert profile["pacing"] == expected_pacing
    assert profile["tone"] == expected_tone
    assert set(profile) == {f.name for f in SEED_VOCABULARY.fields_for(Entity.AUTHOR)}


@pytest.mark.parametrize(
    ("prior_works", "expected_tone"),
    [(0, ["Dark"]), (2, ["Dark"]), (3, ["Dark", "Hopeful"]), (4, ["Hopeful"]), (9, ["Hopeful"])],
)
def test_prior_weight_is_a_parameter(prior_works, expected_tone):
    # Dark on 3 of 3 works; Hopeful only in the scouted profile.
    profile = derive.blend_author_profile([_FAST_DARK] * 3, _SLOW_HOPEFUL, prior_works=prior_works)
    assert profile["tone"] == expected_tone


def test_blend_without_a_scouted_profile_is_the_works_only_profile():
    works = [
        {"pacing": ["Brisk"], "tone": ["Dark", "Grim"]},
        {"pacing": ["Fast-Paced"], "tone": ["Grim", "Dark"]},
        {"pacing": ["Slow-Burn"], "tone": ["Dark", "Unapproved Proposal"]},
        {"tone": ["Hopeful"]},
        {},
    ]
    profile = derive.blend_author_profile(works)
    # The untagged work is ignored: Dark 3 of 4, Grim 2 of 4, Hopeful 1 of 4.
    assert profile["tone"] == ["Dark", "Grim"]
    # Positions 0, 2, 3 over the three works that answered: the median is Brisk.
    assert profile["pacing"] == ["Brisk"]
    assert profile["humor"] == []


def test_blended_tags_are_capped_at_the_field_maximum_most_common_first():
    works = [
        {"humor_style": ["Dry", "Witty"]},
        {"humor_style": ["Witty", "Snarky"]},
        {"humor_style": ["Witty", "Snarky"]},
        {"humor_style": ["Dry", "Snarky"]},
    ]
    assert derive.blend_author_profile(works)["humor_style"] == ["Witty", "Snarky"]


def test_a_scouted_value_outside_the_approved_list_is_ignored_in_the_blend():
    profile = derive.blend_author_profile([_FAST_DARK], {"pacing": ["Glacial"], "tone": ["Unapproved"]})
    assert profile["pacing"] == ["Fast-Paced"]
    # One real work of three counted: Dark has a one-third share and drops out.
    assert profile["tone"] == []


@pytest.mark.parametrize(
    ("derived", "scouted", "field_name", "divergent"),
    [
        ({"pacing": ["Slow-Burn"]}, {"pacing": ["Brisk"]}, "pacing", True),
        ({"pacing": ["Slow-Burn"]}, {"pacing": ["Measured"]}, "pacing", False),
        ({"pacing": ["Slow-Burn"]}, {}, "pacing", False),
        ({"tone": ["Dark"]}, {"tone": ["Hopeful", "Earnest"]}, "tone", True),
        ({"tone": ["Dark", "Grim"]}, {"tone": ["Grim"]}, "tone", False),
        # One side empty is a gap, not a disagreement.
        ({"tone": ["Dark"]}, {"tone": []}, "tone", False),
        ({}, {}, "tone", False),
    ],
)
def test_divergence_flag(derived, scouted, field_name, divergent):
    assert derive.compare_profiles(derived, scouted)[field_name]["divergent"] is divergent


@pytest.mark.parametrize(
    ("n_works", "scouted", "source", "thin"),
    [
        (1, _SLOW_HOPEFUL, "scouted", True),
        (2, _SLOW_HOPEFUL, "scouted", True),
        (3, _SLOW_HOPEFUL, "derived", False),
        (2, None, "derived", True),
        (2, {"pacing": [], "tone": []}, "derived", True),
    ],
)
def test_hard_switch_alternative_uses_the_scouted_profile_below_three_works(n_works, scouted, source, thin):
    profile = derive.author_profile([_FAST_DARK] * n_works, scouted)
    assert (profile.source, profile.thin, profile.tagged_works) == (source, thin, n_works)
    assert profile.tags["pacing"] == (["Slow-Burn"] if source == "scouted" else ["Fast-Paced"])


def test_author_comparison_shows_scouted_works_only_and_blended(results):
    rows = trial.author_comparison(results)
    assert [(row["author"], row["works"]) for row in rows] == [
        ("ann author", ["Alpha", "Beta", "Gamma"]),
        ("Bo Writer", ["Beta", "Delta"]),
    ]
    ann, bo = rows
    # Works' stored tags: Brisk, Brisk, Slow-Burn -> median Brisk. Dark on 2 of 3.
    assert ann["derived"]["pacing"] == ["Brisk"]
    assert ann["derived"]["tone"] == ["Dark"]
    assert ann["derived"]["humor"] == ["Serious"]
    # Matched to the directly scouted author despite the different capitalisation.
    assert ann["scouted"]["pacing"] == ["Slow-Burn"]
    # Merged tags come out in vocabulary order.
    assert ann["scouted"]["tone"] == ["Gritty", "Cynical"]
    # Positions 2, 2, 0 plus the scouted 0 twice: the median is Slow-Burn. No tone reaches half of five.
    assert ann["blended"]["pacing"] == ["Slow-Burn"]
    assert ann["blended"]["tone"] == []
    assert ann["blended"]["humor"] == ["Serious"]
    # A memory-filled value counts like any stored tag: Alpha's Plain plus the scouted Plain.
    assert ann["blended"]["lexicon"] == ["Plain"]
    assert ann["derived"]["perspective"] == []
    assert ann["fields"]["pacing"] == {
        "derived": ["Brisk"],
        "scouted": ["Slow-Burn"],
        "match": False,
        "step_distance": 2,
        "divergent": True,
    }
    assert ann["fields"]["tone"]["jaccard"] == 0.0
    assert ann["divergent_fields"] == ["pacing", "tone"]
    assert ann["hard_switch_source"] == "derived"
    # Bo was not scouted: works only. Brisk + Measured -> lower middle = Measured; Dark on 1 of 2.
    assert bo["scouted"] is None
    assert bo["fields"] is None
    assert bo["divergent_fields"] == []
    assert bo["derived"]["pacing"] == ["Measured"]
    assert bo["blended"] == bo["derived"]
    assert bo["blended"]["tone"] == ["Dark"]


def test_a_scouted_author_with_no_sampled_work_is_still_listed():
    item = trial.TrialItem(Entity.AUTHOR, "Lone Author", name="Lone Author")
    raw = {"pacing": "Brisk"}
    run = trial.CallRecord(Entity.AUTHOR, "Lone Author", 1, raw, trial.validate_scout_output(raw, Entity.AUTHOR))
    merged = merge.combine({"pacing": ["Brisk"]}, {}, None, Entity.AUTHOR)
    rows = trial.author_comparison([trial.ItemResult(item, _good("n"), None, [run], merged=merged)])
    assert [(row["author"], row["works"]) for row in rows] == [("Lone Author", [])]
    assert rows[0]["blended"]["pacing"] == ["Brisk"]
    assert rows[0]["fields"] is None
    assert rows[0]["hard_switch_source"] == "scouted"


# --- radar ---


def _axis_embedder():
    """A fake embedding with one dimension per radar axis; anchors sit at 0 and 1."""
    axes = list(ANCHORS)
    coords: dict[str, tuple[str, float]] = {}
    for axis, (low, high) in ANCHORS.items():
        coords[low] = (axis, 0.0)
        coords[high] = (axis, 1.0)
    coords["brisk; darker than baseline"] = ("pace", 0.9)
    coords["slow"] = ("pace", -0.5)
    calls: list[str] = []

    def embed(text: str) -> list[float]:
        calls.append(text)
        axis, value = coords[text]
        vector = [0.0] * (len(axes) + 1)
        vector[axes.index(axis)] = value
        return vector

    return embed, calls


def test_radar_position_scores_need_no_embedder(results):
    out = trial.radar_comparison(results)
    rows = {row["work"]: row for row in out["works"]}
    assert rows["Alpha"]["a"] is None
    assert rows["Alpha"]["b"]["pacing"] == pytest.approx(2 / 3)
    assert rows["Alpha"]["b"]["humor"] == 0.0
    # Filled from memory: Plain is the bottom of the scale.
    assert rows["Alpha"]["b"]["lexicon"] == 0.0
    assert rows["Alpha"]["b"]["world_building"] is None
    assert rows["Gamma"]["b"]["pacing"] == 0.0
    # Delta lost run 1; runs 2 and 3 agree on Measured.
    assert rows["Delta"]["b"]["pacing"] == pytest.approx(1 / 3)
    # Never classified: no position on any axis.
    assert set(rows["Epsilon"]["b"].values()) == {None}
    assert out["summary"]["pacing"] == {"axis": "pace", "works_compared": 0, "mean_abs_a_minus_b": None}
    assert out["scales"]["pacing"] == [
        {"tag": "Slow-Burn", "position": 0.0},
        {"tag": "Measured", "position": pytest.approx(1 / 3)},
        {"tag": "Brisk", "position": pytest.approx(2 / 3)},
        {"tag": "Fast-Paced", "position": 1.0},
    ]
    assert "c" not in rows["Alpha"]


def test_radar_a_beside_b(results):
    embed, calls = _axis_embedder()
    out = trial.radar_comparison(results, embed)
    rows = {row["work"]: row for row in out["works"]}
    # A: projection of the old text, clamped to [0, 1].
    assert rows["Alpha"]["a"]["pacing"] == pytest.approx(0.9)
    assert rows["Gamma"]["a"]["pacing"] == 0.0
    assert rows["Alpha"]["a"]["humor"] is None
    assert rows["Beta"]["a"]["pacing"] is None
    # A vs B over Alpha (0.9 vs 2/3) and Gamma (0 vs 0).
    assert out["summary"]["pacing"]["works_compared"] == 2
    assert out["summary"]["pacing"]["mean_abs_a_minus_b"] == pytest.approx((0.9 - 2 / 3) / 2)
    assert out["summary"]["humor"]["mean_abs_a_minus_b"] is None
    # 16 anchors + 2 old texts, each embedded exactly once. No per-tag calibration.
    assert len(calls) == 16 + 2
    assert len(set(calls)) == len(calls)


# --- report ---


def test_report_and_markdown_cover_every_section(results):
    embed, _ = _axis_embedder()
    usage = [
        {"phase": "classify", "vendor": "gemini", "model": "m", "calls": 19, "input_tokens": 900, "output_tokens": 90},
        {"phase": "research", "vendor": "gemini", "model": "m", "calls": 11, "input_tokens": 500, "output_tokens": 700},
    ]
    report = trial.build_report(results, runs=3, usage=usage, embed=embed, seconds=1.5)
    json.dumps(report)  # must serialise
    assert report["meta"]["items"] == {"work": 5, "edition": 1, "author": 2, "narrator": 1}
    assert report["meta"]["radar_a_included"] is True
    assert report["meta"]["prior_works"] == 2
    assert report["meta"]["majority_threshold"] == 2
    assert report["meta"]["thin_evidence_fields"] == 5
    alpha = report["items"][0]
    assert alpha["genre"] == "fantasy"
    assert alpha["current_styles"] == {"pacing": "brisk; darker than baseline", "genre": "fantasy"}
    assert alpha["research"] == {
        "search_fired": True,
        "search_queries": ["q1", "q2"],
        "source_count": 2,
        "grounding_sources": 2,
        "stated_sources": 3,
        "verified": True,
        "enough_evidence": True,
        "shortfall": None,
        "attempts": 1,
        "year": 2020,
        "series": None,
        "text": "work:Alpha",
    }
    assert alpha["not_enough_evidence"] is False
    assert alpha["runs"][0]["accepted"]["tone"] == ["Dark", "Grim"]
    assert alpha["runs"][0]["raw"]["genre"] == "Fantasy"
    assert alpha["runs"][0]["rejections"][0]["rule"] == "unknown_field"
    assert alpha["runs"][1]["normalised"] == [["pacing", "fast paced", "Fast-Paced"]]
    assert alpha["repeat_research"]["text"] == "work:Alpha#2"
    assert alpha["repeat_run"]["accepted"]["pacing"] == ["Brisk"]
    assert alpha["research"]["attempts"] == 1
    assert alpha["memory_gate"] == {"passed": True, "reason": "year and series agree"}
    assert alpha["memory_probe"]["detail"] == "a lighthouse keeper"
    assert alpha["memory_run"]["provenance"] == "memory"
    assert alpha["runs"][0]["provenance"] == "evidence"
    assert alpha["stored"]["coverage"] == {"fields": 14, "evidence": 3, "memory": 3, "empty": 8}
    assert alpha["stored"]["thin"] is True
    assert alpha["stored"]["tags"]["pacing"] == [
        {"name": "Brisk", "provenance": "evidence", "proposed": False, "disputed": False}
    ]
    assert alpha["stored"]["tags"]["lexicon"] == [
        {"name": "Plain", "provenance": "memory", "proposed": False, "disputed": False}
    ]
    delta = next(i for i in report["items"] if i["key"] == "Delta")
    assert delta["memory_probe"] is None
    assert delta["memory_probe_error"] == "RuntimeError: probe quota"
    assert delta["memory_gate"] == {"passed": False, "reason": "memory probe failed"}
    assert delta["memory_run"] is None
    epsilon = next(i for i in report["items"] if i["key"] == "Epsilon")
    assert epsilon["not_enough_evidence"] is True
    assert epsilon["research"]["search_fired"] is False
    assert epsilon["research"]["shortfall"] == "search did not fire"
    assert epsilon["runs"] == []
    assert epsilon["stored"] is None
    assert epsilon["memory_probe"] is None
    assert epsilon["memory_gate"] == {"passed": False, "reason": "no verified research to check memory against"}
    solo = next(i for i in report["items"] if i["key"] == "Solo Scribe")
    assert solo["research"] is None
    assert solo["research_error"] == "RuntimeError: quota"

    text = trial.render_markdown(report)
    assert "then 3 ungrounded classification runs of that note" in text
    assert "| work | 5 | 4 | 1 | 0 | 5 | 4 | 1 | search did not fire 1 | 1.60 | 1.60 |" in text
    assert "| research | gemini | m | 11 | 500 | 700 |" in text
    assert "| classify | gemini | m | 19 | 900 | 90 |" in text
    assert "| work | 12 | 1 | 10 | 8 | 83% | 67% | 1 |" in text
    assert "| not_an_object | 2 |" in text
    assert "| work:tone | 4 | 3 | 1.00 / 25% | 1.00 / 25% | 2.00 / 0% | 0 (max 3) |" in text
    assert "- `work:tone`, Alpha (3 runs): AND Dark · majority Dark · OR Dark, Grim, Hopeful" in text
    assert "- `work:tone`, Delta (2 runs): AND — · majority — · OR Quietly Menacing" in text
    assert "2 works were researched a second time; 1 could be compared; the evidence verdict changed for 1. " in text
    assert "| work:tone | Quietly Menacing | 2 | Beta; Delta |" in text
    assert "### Work: Alpha [fantasy]" in text
    assert "Search fired: **yes** (research calls: 1). Sources: 2. Verified: True. Queries: q1; q2." in text
    assert "Search fired: **NO** (research calls: 1). Sources: 0. Verified: True. Queries: none." in text
    assert "**Not enough evidence (search did not fire): nothing was classified.**" in text
    assert "**Not enough evidence (not verified): nothing was classified.**" in text
    assert "Research call failed: RuntimeError: quota" in text
    assert "| pacing | brisk; darker than baseline | Brisk | Fast-Paced | Brisk | Fast-Paced | Brisk |" in text
    assert "| lexicon | — | — | — | — | Plain | Plain (memory) |" in text
    assert (
        "| tone | — | Dark, Quietly Menacing (proposed) | Dark, Quietly Menacing (proposed) | Dark, Quietly Menacing (proposed) | (not asked) | Dark, Quietly Menacing (proposed) |"
        in text
    )
    assert "| genre (dropped field) | fantasy | — | — | — | — | — |" in text
    assert (
        "Memory gate: **passed** (year and series agree). Memory said: known True, year 2020, series none, "
        "detail a lighthouse keeper. Fields: 3 from evidence, 3 from memory, 8 empty — THIN." in text
    )
    assert (
        "Memory gate: **failed** (model declined). Memory said: known False, year None, series none. Fields: 2 from evidence, 0 from memory, 12 empty — THIN."
        in text
    )
    assert "Memory gate: **failed** (no verified research to check memory against)." in text
    assert (
        "| work | 5 | 3 | 1 | 1 | 4 | model declined ×1; year differs (memory 2015, research 2020) ×1; memory probe failed ×1; no verified research to check memory against ×1 |"
        in text
    )
    assert "| work | 4 | 14 | 2.00 | 0.75 | 11.25 | 4 |" in text
    assert "| work:lexicon | 4 | 0 | 1 | 0% | 25% |" in text
    assert "| work:pacing | 4 | 4 | 0 | 100% | 100% |" in text
    assert "| work:pacing | 1 | 1 | 100% | 1.00 |" in text
    assert "- `work:pacing`, Alpha: evidence Brisk · memory Fast-Paced" in text
    assert "| edition:performance_type | 1 | 1 | 100% | n/a |" in text
    assert (
        "edition:production_quality |"
        not in text.split("## Where evidence and memory both answered")[1].split("## When the research")[0]
    )
    assert '- Run 1, `humor`: "none (not a comedy)" rejected by **parentheses**' in text
    assert '- Run 2, `pacing`: "fast paced" normalised to Fast-Paced' in text
    assert "(no JSON: RuntimeError: boom)" in text
    assert "(no JSON: unparseable)" in text
    assert "### ann author (3 tagged works: Alpha; Beta; Gamma)" in text
    assert "Divergent fields: pacing, tone. The hard-switch alternative would use: derived." in text
    assert "| pacing | Slow-Burn | Brisk | Slow-Burn | ⚠ |" in text
    assert "| pacing | (not scouted) | Measured | Measured |  |" in text
    assert "| Alpha | 0.90 / 0.67 |" in text
    assert "100% ⚠" in text
    assert "calibrat" not in text.lower()


def test_markdown_says_when_a_was_not_computed_and_usage_is_absent(results):
    text = trial.render_markdown(trial.build_report(results, runs=3))
    assert "A was not computed (run with `--radar-a`)." in text
    assert "The client reported no token usage." in text


def test_an_embedding_failure_keeps_the_scout_results_and_reports_b_only(results):
    def broken_embed(text: str) -> list[float]:
        raise ValueError("API key not valid")

    report = trial.build_report(results, runs=3, embed=broken_embed)
    assert report["meta"]["radar_error"] == "ValueError: API key not valid"
    assert report["meta"]["radar_a_included"] is False
    assert report["rates"]["all"]["calls"] == 18
    alpha = next(row for row in report["radar"]["works"] if row["work"] == "Alpha")
    assert alpha["b"]["pacing"] == pytest.approx(2 / 3)
    assert alpha["a"] is None
    assert "Embedding failed, so only B is shown: ValueError: API key not valid" in trial.render_markdown(report)


# --- command line ---


def _exploding_factory():
    raise AssertionError("this run must not build a scout or an embedder")


def _write_sample(tmp_path):
    source = tmp_path / "sample.json"
    source.write_text(json.dumps(SAMPLE), encoding="utf-8")
    return source


def test_dry_run_makes_no_calls_and_writes_nothing(tmp_path, capsys):
    out_dir = tmp_path / "out"
    code = trial.main(
        [str(_write_sample(tmp_path)), "--dry-run", "--radar-a", "--out-dir", str(out_dir)],
        scout_factory=_exploding_factory,
        embedder_factory=_exploding_factory,
    )
    printed = capsys.readouterr().out
    assert code == 0
    assert not out_dir.exists()
    assert "Grounded research calls: 14." in printed
    assert "Classification calls: up to 32 (3 per item with evidence)." in printed
    assert "Memory calls: up to 18 (one probe and, if the gate passes, one classification per item)." in printed
    assert "Embedding calls: up to 18." in printed
    assert "--- sample work memory probe prompt ---" in printed
    assert "--- sample work research prompt (Alpha) ---" in printed
    assert "--- sample edition research prompt (Alpha (audiobook)) ---" in printed
    assert "--- sample narrator research prompt (Nia Narrator) ---" in printed
    assert "--- sample work classify prompt ---" in printed
    assert "Dry run: no API calls made, nothing written." in printed


def test_main_writes_both_reports_and_honours_limit_runs_and_repeat(tmp_path):
    out_dir = tmp_path / "out"
    scout = FakeScout()
    argv = [str(_write_sample(tmp_path)), "--limit", "1", "--workers", "1", "--runs", "2", "--repeat-research", "0"]
    code = trial.main(
        [*argv, "--out-dir", str(out_dir)], scout_factory=lambda: scout, embedder_factory=_exploding_factory
    )
    assert code == 0
    written = sorted(p.name for p in out_dir.iterdir())
    assert [re.sub(r"\d{8}T\d{6}Z", "STAMP", name) for name in written] == [
        "style_trial_STAMP.json",
        "style_trial_STAMP.md",
    ]
    assert scout.research_calls == [
        ("work", "Alpha"),
        ("edition", "Alpha (audiobook)"),
        ("author", "ann author"),
        ("narrator", "Nia Narrator"),
    ]
    assert len(scout.classify_calls) == 6
    report = json.loads((out_dir / written[0]).read_text(encoding="utf-8"))
    assert report["meta"]["runs"] == 2
    assert report["rates"]["all"]["calls"] == 6
    assert report["research_repeat"]["items_repeated"] == 0
    assert report["meta"]["radar_a_included"] is False


def test_a_second_run_in_the_same_second_refuses_to_overwrite(tmp_path, monkeypatch):
    class _FrozenClock:
        @staticmethod
        def now(tz=None):
            return datetime(2026, 12, 11, 9, 30, 0, tzinfo=UTC)

    monkeypatch.setattr(trial, "datetime", _FrozenClock)
    argv = [str(_write_sample(tmp_path)), "--limit", "1", "--workers", "1", "--repeat-research", "0"]
    argv = [*argv, "--out-dir", str(tmp_path / "out")]
    assert trial.main(argv, scout_factory=FakeScout, embedder_factory=_exploding_factory) == 0
    report_path = tmp_path / "out" / "style_trial_20261211T093000Z.json"
    first = report_path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        trial.main(argv, scout_factory=FakeScout, embedder_factory=_exploding_factory)
    assert report_path.read_text(encoding="utf-8") == first


class _MeteredLLM:
    """Stands in for a real provider: answers, and meters through the module's hook."""

    def generate_with_grounding(self, prompt: str) -> grounded_llm.GroundedAnswer:
        grounded_llm.record_llm_call("gemini", "fake-model", 300, 500)
        text = "Evidence.\nYEAR: 2020\nSERIES: none\nVERIFIED: true\nSOURCES: 2"
        return grounded_llm.GroundedAnswer(text, ("q",), ("https://a", "https://b"))

    def generate(self, prompt: str, grounded: bool = True) -> str:
        assert grounded is False, "classification must not be grounded"
        grounded_llm.record_llm_call("gemini", "fake-model", 100, 20)
        return '{"pacing": "Brisk"}'


def test_usage_is_split_by_phase_and_the_metering_hook_is_restored(tmp_path):
    hooks_before = (grounded_llm.record_llm_call, scout_utils.record_llm_call)
    code = trial.main(
        [str(_write_sample(tmp_path)), "--limit", "1", "--out-dir", str(tmp_path / "out")],
        scout_factory=lambda: EvidenceStyleScout(api_key="fake-key", llm=_MeteredLLM()),
        embedder_factory=_exploding_factory,
    )
    assert code == 0
    assert (grounded_llm.record_llm_call, scout_utils.record_llm_call) == hooks_before
    (report_path,) = (tmp_path / "out").glob("style_trial_*.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    # Four items researched once, plus the one work researched again; each note classified
    # three times, plus once for the repeat.
    # Every ungrounded answer here is the same JSON, so each probe has no KNOWN line, the gate
    # fails, and no memory classification is made: four probes, nothing in a "memory" phase.
    assert [u["phase"] for u in report["usage"]] == ["classify", "probe", "research"]
    assert report["usage"][1] == {
        "phase": "probe",
        "vendor": "gemini",
        "model": "fake-model",
        "calls": 4,
        "input_tokens": 400,
        "output_tokens": 80,
    }
    assert report["memory_gate"]["all"]["reasons"] == {"no KNOWN line": 4}
    assert [report["usage"][0], report["usage"][2]] == [
        {
            "phase": "classify",
            "vendor": "gemini",
            "model": "fake-model",
            "calls": 13,
            "input_tokens": 1300,
            "output_tokens": 260,
        },
        {
            "phase": "research",
            "vendor": "gemini",
            "model": "fake-model",
            "calls": 5,
            "input_tokens": 1500,
            "output_tokens": 2500,
        },
    ]
    assert report["evidence"]["all"]["search_fired"] == 4


def test_metering_hook_is_restored_when_the_run_raises():
    hooks_before = (grounded_llm.record_llm_call, scout_utils.record_llm_call)
    with pytest.raises(RuntimeError, match="boom"), trial.capture_usage():
        assert grounded_llm.record_llm_call is not hooks_before[0]
        raise RuntimeError("boom")
    assert (grounded_llm.record_llm_call, scout_utils.record_llm_call) == hooks_before
