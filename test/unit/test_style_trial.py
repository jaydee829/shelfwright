"""Report maths for the style vocabulary trial, driven by a scripted fake scout. No API calls."""

import json
import re
from datetime import UTC, datetime

import pytest

from agentic_librarian.api.analysis_style import ANCHORS
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts import utils as scout_utils
from agentic_librarian.scouts.metadata_scout import StyleScout
from agentic_librarian.style_vocab import derive, radar, trial
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity

SAMPLE = {
    "works": [
        {
            "title": "Alpha",
            "authors": ["Ann Author"],
            "series": "Greek Letters",
            "narrators": ["Nia Narrator"],
            "current_styles": {"pacing": "brisk; darker than baseline", "genre": "fantasy"},
        },
        {"title": "Beta", "authors": ["Ann Author", "Bo Writer"], "narrators": [], "current_styles": {}},
        {"title": "Gamma", "authors": ["Ann Author"], "current_styles": {"pacing": "slow"}},
        {"title": "Delta", "authors": ["Bo Writer"], "current_styles": {}},
    ],
    "authors": [{"name": "ann author", "current_styles": {"tone": "wry"}}, {"name": "Solo Scribe"}],
    "narrators": [{"name": "Nia Narrator", "current_styles": {"pacing": "steady"}}],
}

# What the fake scout answers, per (entity, key), one entry per run.
SCRIPT = {
    ("work", "Alpha"): [
        {"pacing": "Brisk", "humor": "Serious", "tone": ["Dark", "Grim"], "genre": "Fantasy"},
        {"pacing": "Fast-Paced", "humor": "Serious", "tone": ["Dark"]},
    ],
    ("work", "Beta"): [
        {"pacing": "Brisk", "tone": ["Dark", "Quietly Menacing"]},
        {"pacing": "Brisk", "tone": ["Dark", "Quietly Menacing"]},
    ],
    ("work", "Gamma"): [
        {"pacing": "Slow-Burn", "tone": ["Hopeful"], "humor": "none (not a comedy)"},
        None,
    ],
    ("work", "Delta"): [RuntimeError("quota"), {"pacing": "Measured", "tone": ["Quietly Menacing"]}],
    ("edition", "Alpha (audiobook)"): [
        {"production_quality": "Clean Audio", "performance_type": ["Solo Narration"]},
        {"production_quality": "Studio Polish", "performance_type": ["Solo Narration"]},
    ],
    ("author", "ann author"): [
        {"pacing": "Fast-Paced", "tone": ["Dark", "Cynical"]},
        {"pacing": "Fast-Paced", "tone": ["Dark", "Cynical"]},
    ],
    ("author", "Solo Scribe"): [{}, {}],
    ("narrator", "Nia Narrator"): [
        {"pacing": "Measured", "consistency": "Steady", "accent_dialect": ["British Accent"]},
        {"pacing": "Measured", "consistency": "Steady", "accent_dialect": []},
    ],
}


class FakeScout:
    """Answers from SCRIPT and records how it was called. Thread-safe enough: one list append."""

    def __init__(self):
        self.calls: list[tuple[str, str, bool]] = []
        self._seen: dict[tuple[str, str], int] = {}

    def _answer(self, entity: str, key: str, grounded: bool):
        self.calls.append((entity, key, grounded))
        index = self._seen.get((entity, key), 0)
        self._seen[(entity, key)] = index + 1
        answer = SCRIPT[(entity, key)][index]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def scout_work_vocab(self, title, authors, series=None, grounded=True):
        return self._answer("work", title, grounded)

    def scout_author_vocab(self, name, grounded=True):
        return self._answer("author", name, grounded)

    def scout_narrator_vocab(self, name, grounded=True):
        return self._answer("narrator", name, grounded)

    def scout_edition_vocab(self, title, authors, narrators, grounded=True):
        return self._answer("edition", f"{title} (audiobook)", grounded)


@pytest.fixture(scope="module")
def items():
    return trial.load_items(SAMPLE)


@pytest.fixture(scope="module")
def records(items):
    # workers=1 keeps the scripted run order deterministic.
    return trial.run_trial(items, FakeScout(), runs=2, grounded=True, workers=1)


def test_load_items_builds_work_edition_author_and_narrator_items(items):
    assert [(i.entity, i.key) for i in items] == [
        (Entity.WORK, "Alpha"),
        (Entity.EDITION, "Alpha (audiobook)"),
        (Entity.WORK, "Beta"),
        (Entity.WORK, "Gamma"),
        (Entity.WORK, "Delta"),
        (Entity.AUTHOR, "ann author"),
        (Entity.AUTHOR, "Solo Scribe"),
        (Entity.NARRATOR, "Nia Narrator"),
    ]
    alpha = items[0]
    assert alpha.known_names.title == "Alpha"
    assert alpha.known_names.series == "Greek Letters"
    assert alpha.known_names.authors == ("Ann Author",)
    assert alpha.known_names.narrators == ("Nia Narrator",)
    assert items[5].known_names.authors == ("ann author",)
    assert items[7].known_names.narrators == ("Nia Narrator",)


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


def test_every_item_is_scouted_once_per_run_in_the_requested_mode(items):
    scout = FakeScout()
    out = trial.run_trial(items, scout, runs=2, grounded=False, workers=1)
    assert len(out) == 16
    assert len(scout.calls) == 16
    assert {grounded for _, _, grounded in scout.calls} == {False}
    assert [(r.key, r.run) for r in out[:4]] == [
        ("Alpha", 1),
        ("Alpha", 2),
        ("Alpha (audiobook)", 1),
        ("Alpha (audiobook)", 2),
    ]


def test_a_failed_call_is_recorded_and_does_not_stop_the_run(records):
    delta = [r for r in records if r.key == "Delta"]
    assert delta[0].error == "RuntimeError: quota"
    assert not delta[0].parsed
    assert delta[1].parsed
    assert delta[1].validation.accepted["pacing"] == ["Measured"]


def test_call_rates(records):
    rates = trial.call_rates(records)
    # Alpha run 1 (genre), Gamma run 1 (bad humor), Gamma run 2 (None) and Delta run 1 (error) are not valid.
    assert rates["work"] == {
        "calls": 8,
        "errors": 1,
        "parsed": 6,
        "schema_valid": 4,
        "parse_rate": 0.75,
        "schema_valid_rate": 0.5,
    }
    assert rates["edition"]["schema_valid_rate"] == 1.0
    assert rates["author"]["schema_valid"] == 4
    # The narrator's "British Accent" is a name rejection.
    assert rates["narrator"]["schema_valid"] == 1
    assert rates["all"]["calls"] == 16
    assert rates["all"]["parsed"] == 14
    assert rates["all"]["schema_valid"] == 11


def test_rejection_counts_by_rule_and_field(records):
    counts = trial.rejection_counts(records)
    assert counts["by_rule"] == {"not_an_object": 2, "unknown_field": 1, "parentheses": 1, "name": 1}
    assert counts["by_field"] == {
        "narrator:accent_dialect": {"name": 1},
        "work:(whole response)": {"not_an_object": 2},
        "work:genre": {"unknown_field": 1},
        "work:humor": {"parentheses": 1},
    }


def test_empty_field_rates_are_over_parsed_answers(records):
    empty = trial.empty_field_rates(records)
    assert empty["work:pacing"] == {"empty": 0, "answers": 6, "rate": 0.0}
    # humor answered by Alpha twice only; Gamma's was rejected.
    assert empty["work:humor"] == {"empty": 4, "answers": 6, "rate": pytest.approx(4 / 6)}
    assert empty["work:style"]["rate"] == 1.0
    assert empty["narrator:accent_dialect"] == {"empty": 2, "answers": 2, "rate": 1.0}
    assert empty["author:pacing"] == {"empty": 2, "answers": 4, "rate": 0.5}
    assert empty["edition:performance_type"]["rate"] == 0.0


def test_proposed_tags_count_distinct_items_not_runs(records):
    assert trial.proposed_tag_counts(records) == [
        {"field": "work:tone", "tag": "Quietly Menacing", "items": 2, "suggested_by": ["Beta", "Delta"]}
    ]


def test_tag_spread(records):
    spread = trial.tag_spread(records)
    pacing = spread["work:pacing"]
    assert pacing["counts"] == {"Slow-Burn": 1, "Measured": 1, "Brisk": 3, "Fast-Paced": 1}
    assert pacing["unused"] == []
    assert pacing["top_tag"] == "Brisk"
    assert pacing["top_share"] == 0.5
    assert pacing["dominated"] is False
    tone = spread["work:tone"]
    assert tone["counts"]["Dark"] == 4
    assert tone["top_share"] == pytest.approx(4 / 6)
    assert tone["dominated"] is True
    assert "Quietly Menacing" not in tone["counts"]
    assert "Elegiac" in tone["unused"]
    assert spread["work:style"]["top_tag"] is None
    assert spread["work:style"]["top_share"] == 0.0


def test_run_agreement(records):
    agreement = trial.run_agreement(records)
    # Two parsed runs exist for Alpha and Beta only (Gamma and Delta each lost a run).
    assert agreement["work:pacing"] == {
        "items": 2,
        "exact_rate": 0.5,
        "mean_jaccard": 0.5,
        "mean_step_distance": 0.5,
    }
    # Alpha: {Dark, Grim} vs {Dark} = 0.5; Beta: identical incl. the proposal = 1.0.
    assert agreement["work:tone"] == {
        "items": 2,
        "exact_rate": 0.5,
        "mean_jaccard": 0.75,
        "mean_step_distance": None,
    }
    # Never answered: the runs agree on emptiness, and there is no overlap to average.
    assert agreement["work:style"] == {"items": 2, "exact_rate": 1.0, "mean_jaccard": None, "mean_step_distance": None}
    assert agreement["edition:production_quality"]["mean_step_distance"] == 1.0
    assert agreement["narrator:consistency"]["exact_rate"] == 1.0
    assert agreement["author:tone"]["mean_jaccard"] == 1.0


@pytest.mark.parametrize(
    ("positions", "expected"),
    [([2], 2), ([0, 3], 0), ([3, 0, 2], 2), ([0, 1, 2, 3], 1), ([3, 3, 0, 0], 0), ([1, 1, 2, 3, 3], 2)],
)
def test_lower_median_takes_the_lower_middle_on_an_even_count(positions, expected):
    assert derive.lower_median(positions) == expected


def test_lower_median_of_nothing_is_an_error():
    with pytest.raises(ValueError, match="no values"):
        derive.lower_median([])


@pytest.mark.parametrize(
    ("share", "min_works", "expected_tone"),
    [
        # Dark on 3 of 4 works, Grim on 2 of 4, Hopeful on 1 of 4.
        (0.5, 2, ["Dark", "Grim"]),
        (0.75, 2, ["Dark"]),
        (0.25, 1, ["Dark", "Grim", "Hopeful"]),
        (0.9, 2, []),
    ],
)
def test_derived_profile_keeps_tags_on_a_clear_share_of_works(share, min_works, expected_tone):
    works = [
        {"pacing": ["Brisk"], "tone": ["Dark", "Grim"]},
        {"pacing": ["Fast-Paced"], "tone": ["Grim", "Dark"]},
        {"pacing": ["Slow-Burn"], "tone": ["Dark", "Unapproved Proposal"]},
        {"tone": ["Hopeful"]},
    ]
    profile = derive.derive_author_profile(works, share=share, min_works=min_works)
    assert profile["tone"] == expected_tone
    # Positions 0, 2, 3 over the three works that answered: the median is Brisk.
    assert profile["pacing"] == ["Brisk"]
    assert profile["humor"] == []
    assert set(profile) == {f.name for f in SEED_VOCABULARY.fields_for(Entity.AUTHOR)}


def test_derived_tags_are_capped_at_the_field_maximum_most_common_first():
    works = [
        {"humor_style": ["Dry", "Witty"]},
        {"humor_style": ["Witty", "Snarky"]},
        {"humor_style": ["Witty", "Snarky"]},
        {"humor_style": ["Dry", "Snarky"]},
    ]
    assert derive.derive_author_profile(works, share=0.5)["humor_style"] == ["Witty", "Snarky"]


def test_author_comparison_lists_authors_with_two_or_more_parsed_works(items, records):
    rows = trial.author_comparison(items, records)
    assert [(row["author"], row["works"]) for row in rows] == [
        ("Ann Author", ["Alpha", "Beta", "Gamma"]),
        ("Bo Writer", ["Beta", "Delta"]),
    ]
    ann, bo = rows
    # Works' first parsed runs: Brisk, Brisk, Slow-Burn -> median Brisk. Dark on 2 of 3.
    assert ann["derived"]["pacing"] == ["Brisk"]
    assert ann["derived"]["tone"] == ["Dark"]
    # Matched to the directly scouted author despite the different capitalisation.
    assert ann["scouted"]["pacing"] == ["Fast-Paced"]
    assert ann["fields"]["pacing"] == {
        "derived": ["Brisk"],
        "scouted": ["Fast-Paced"],
        "match": False,
        "step_distance": 1,
    }
    assert ann["fields"]["tone"] == {
        "derived": ["Dark"],
        "scouted": ["Dark", "Cynical"],
        "match": False,
        "jaccard": 0.5,
    }
    assert ann["fields"]["style"] == {"derived": [], "scouted": [], "match": True, "jaccard": None}
    assert ann["fields"]["humor"]["step_distance"] is None
    # Bo was not scouted directly: derived only. Brisk + Measured -> lower middle = Measured.
    assert bo["derived"]["pacing"] == ["Measured"]
    assert bo["scouted"] is None
    assert bo["fields"] is None


def _axis_embedder():
    """A 9-d fake embedding: one dimension per radar axis, anchors at 0 and 1 on their axis.

    Scale tags are placed at a known coordinate so calibrated positions are predictable;
    pacing is deliberately given an out-of-order coordinate for one tag.
    """
    axes = list(ANCHORS)
    coords: dict[str, tuple[str, float]] = {}
    for axis, (low, high) in ANCHORS.items():
        coords[low] = (axis, 0.0)
        coords[high] = (axis, 1.0)
    for style_field in radar.radar_fields():
        steps = len(style_field.approved_tags)
        for index, tag in enumerate(style_field.approved_tags):
            coords[radar.calibration_text(style_field, tag)] = (style_field.radar_axis, (index + 1) / (steps + 1))
    pacing = SEED_VOCABULARY.get(Entity.WORK, "pacing")
    coords[radar.calibration_text(pacing, pacing.tag("Brisk"))] = ("pace", 0.1)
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


def test_radar_b_only_needs_no_embedder(items, records):
    out = trial.radar_comparison(items, records)
    rows = {row["work"]: row for row in out["works"]}
    assert rows["Alpha"]["a"] is None
    assert rows["Alpha"]["c"] is None
    assert rows["Alpha"]["b"]["pacing"] == pytest.approx(2 / 3)
    assert rows["Alpha"]["b"]["humor"] == 0.0
    assert rows["Alpha"]["b"]["lexicon"] is None
    assert rows["Gamma"]["b"]["pacing"] == 0.0
    # Delta's first parsed run is its second call.
    assert rows["Delta"]["b"]["pacing"] == pytest.approx(1 / 3)
    assert out["summary"]["pacing"] == {
        "axis": "pace",
        "mean_abs_a_minus_b": None,
        "mean_abs_b_minus_c": None,
        "mean_abs_a_minus_c": None,
        "c_monotonic": None,
    }
    assert out["scales"]["pacing"][3] == {"tag": "Fast-Paced", "b_position": 1.0, "c_calibrated": None}


def test_radar_a_b_c_side_by_side(items, records):
    embed, calls = _axis_embedder()
    out = trial.radar_comparison(items, records, embed, include_a=True, include_c=True)
    rows = {row["work"]: row for row in out["works"]}
    # A: projection of the old text, clamped to [0, 1].
    assert rows["Alpha"]["a"]["pacing"] == pytest.approx(0.9)
    assert rows["Gamma"]["a"]["pacing"] == 0.0
    assert rows["Alpha"]["a"]["humor"] is None
    assert rows["Beta"]["a"]["pacing"] is None
    # C: the tag's calibrated position, read from the table (no per-work embedding).
    assert rows["Alpha"]["c"]["pacing"] == pytest.approx(0.1)
    assert rows["Gamma"]["c"]["pacing"] == pytest.approx(0.2)
    assert rows["Alpha"]["c"]["humor"] == pytest.approx(0.2)
    assert rows["Alpha"]["c"]["lexicon"] is None
    assert out["scales"]["pacing"] == [
        {"tag": "Slow-Burn", "b_position": 0.0, "c_calibrated": pytest.approx(0.2)},
        {"tag": "Measured", "b_position": pytest.approx(1 / 3), "c_calibrated": pytest.approx(0.4)},
        {"tag": "Brisk", "b_position": pytest.approx(2 / 3), "c_calibrated": pytest.approx(0.1)},
        {"tag": "Fast-Paced", "b_position": 1.0, "c_calibrated": pytest.approx(0.8)},
    ]
    summary = out["summary"]
    # The planted out-of-order Brisk is caught; every other scale keeps its order.
    assert summary["pacing"]["c_monotonic"] is False
    assert summary["humor"]["c_monotonic"] is True
    # A vs B over Alpha (0.9 vs 2/3) and Gamma (0 vs 0).
    assert summary["pacing"]["mean_abs_a_minus_b"] == pytest.approx((0.9 - 2 / 3) / 2)
    # B vs C over Alpha, Beta (both Brisk: 2/3 vs 0.1), Gamma (0 vs 0.2), Delta (1/3 vs 0.4).
    assert summary["pacing"]["mean_abs_b_minus_c"] == pytest.approx((2 * (2 / 3 - 0.1) + 0.2 + (0.4 - 1 / 3)) / 4)
    assert summary["pacing"]["mean_abs_a_minus_c"] == pytest.approx((0.8 + 0.2) / 2)
    assert summary["humor"]["mean_abs_a_minus_b"] is None
    # 16 anchors + 34 scale tags + 2 old texts, each embedded exactly once.
    assert len(calls) == 16 + 34 + 2
    assert len(set(calls)) == len(calls)


def test_radar_c_without_a_embeds_no_old_text(items, records):
    embed, calls = _axis_embedder()
    out = trial.radar_comparison(items, records, embed, include_a=False, include_c=True)
    assert all(row["a"] is None for row in out["works"])
    assert len(calls) == 16 + 34


def test_report_and_markdown_cover_every_section(items, records):
    embed, _ = _axis_embedder()
    usage = [{"vendor": "gemini", "model": "m", "calls": 16, "input_tokens": 1000, "output_tokens": 200}]
    report = trial.build_report(
        items, records, grounded=True, runs=2, usage=usage, embed=embed, include_a=True, include_c=True, seconds=1.5
    )
    json.dumps(report)  # must serialise
    assert report["meta"]["items"] == {"work": 4, "edition": 1, "author": 2, "narrator": 1}
    assert report["meta"]["radar_a_included"] is True
    alpha = report["items"][0]
    assert alpha["current_styles"] == {"pacing": "brisk; darker than baseline", "genre": "fantasy"}
    assert alpha["runs"][0]["accepted"]["tone"] == ["Dark", "Grim"]
    assert alpha["runs"][0]["raw"]["genre"] == "Fantasy"
    assert alpha["runs"][0]["rejections"][0]["rule"] == "unknown_field"

    text = trial.render_markdown(report)
    assert "Mode: **grounded**" in text
    assert "| work | 8 | 1 | 6 | 4 | 75% | 50% |" in text
    assert "| gemini | m | 16 | 1000 | 200 |" in text
    assert "| not_an_object | 2 |" in text
    assert "| work:tone | Quietly Menacing | 2 | Beta; Delta |" in text
    assert "| pacing | brisk; darker than baseline | Brisk | Fast-Paced |" in text
    assert "| genre (dropped field) | fantasy | — | — |" in text
    assert "| tone | — | Dark, Quietly Menacing (proposed) | Dark, Quietly Menacing (proposed) |" in text
    assert '- Run 1, `humor`: "none (not a comedy)" rejected by **parentheses**' in text
    assert "(no JSON: RuntimeError: quota)" in text
    assert "(no JSON: unparseable)" in text
    assert "### Ann Author (3 works: Alpha; Beta; Gamma)" in text
    assert "| pacing | Brisk | Fast-Paced | no | 1.00 |" in text
    assert "(not scouted)" in text
    assert "| NO |" in text  # pacing calibration out of order
    assert "| Alpha | 0.90 / 0.67 / 0.10 |" in text
    assert "67% ⚠" in text


def test_markdown_says_when_a_and_c_were_not_computed(items, records):
    report = trial.build_report(items, records, grounded=False, runs=2)
    text = trial.render_markdown(report)
    assert "Mode: **ungrounded**" in text
    assert "A was not computed" in text
    assert "C was not computed" in text
    assert "The client reported no token usage." in text


def test_an_embedding_failure_keeps_the_scout_results_and_reports_b_only(items, records):
    def broken_embed(text: str) -> list[float]:
        raise ValueError("API key not valid")

    report = trial.build_report(
        items, records, grounded=True, runs=2, embed=broken_embed, include_a=True, include_c=True
    )
    assert report["meta"]["radar_error"] == "ValueError: API key not valid"
    assert report["meta"]["radar_a_included"] is False
    assert report["meta"]["radar_c_included"] is False
    assert report["rates"]["all"]["calls"] == 16
    alpha = next(row for row in report["radar"]["works"] if row["work"] == "Alpha")
    assert alpha["b"]["pacing"] == pytest.approx(2 / 3)
    assert alpha["a"] is None
    assert alpha["c"] is None
    assert "Embedding failed, so only B is shown: ValueError: API key not valid" in trial.render_markdown(report)


def _exploding_factory():
    raise AssertionError("a dry run must not build a scout or an embedder")


def test_dry_run_makes_no_calls_and_writes_nothing(tmp_path, capsys):
    source = tmp_path / "sample.json"
    source.write_text(json.dumps(SAMPLE), encoding="utf-8")
    out_dir = tmp_path / "out"
    code = trial.main(
        [str(source), "--dry-run", "--radar-a", "--out-dir", str(out_dir)],
        scout_factory=_exploding_factory,
        embedder_factory=_exploding_factory,
    )
    printed = capsys.readouterr().out
    assert code == 0
    assert not out_dir.exists()
    assert "Scout calls: 16 (grounded, 2 per item)" in printed
    assert "Embedding calls: up to 52" in printed
    assert "--- sample work prompt (Alpha) ---" in printed
    assert "--- sample edition prompt (Alpha (audiobook)) ---" in printed
    assert "--- sample narrator prompt (Nia Narrator) ---" in printed
    assert "Dry run: no API calls made, nothing written." in printed


def test_main_writes_both_reports_and_honours_limit_and_mode(tmp_path):
    source = tmp_path / "sample.json"
    source.write_text(json.dumps(SAMPLE), encoding="utf-8")
    out_dir = tmp_path / "out"
    scout = FakeScout()
    code = trial.main(
        [str(source), "--ungrounded", "--limit", "1", "--workers", "1", "--no-radar-c", "--out-dir", str(out_dir)],
        scout_factory=lambda: scout,
        embedder_factory=_exploding_factory,
    )
    assert code == 0
    written = sorted(p.name for p in out_dir.iterdir())
    assert [re.sub(r"\d{8}T\d{6}Z", "STAMP", name) for name in written] == [
        "style_trial_ungrounded_STAMP.json",
        "style_trial_ungrounded_STAMP.md",
    ]
    assert sorted(set(scout.calls)) == [
        ("author", "ann author", False),
        ("edition", "Alpha (audiobook)", False),
        ("narrator", "Nia Narrator", False),
        ("work", "Alpha", False),
    ]
    report = json.loads((out_dir / written[0]).read_text(encoding="utf-8"))
    assert report["meta"]["grounded"] is False
    assert report["rates"]["all"]["calls"] == 8
    assert report["meta"]["radar_c_included"] is False


def test_a_second_run_in_the_same_second_refuses_to_overwrite(tmp_path, monkeypatch):
    class _FrozenClock:
        @staticmethod
        def now(tz=None):
            return datetime(2026, 12, 11, 9, 30, 0, tzinfo=UTC)

    monkeypatch.setattr(trial, "datetime", _FrozenClock)
    source = tmp_path / "sample.json"
    source.write_text(json.dumps(SAMPLE), encoding="utf-8")
    argv = [str(source), "--limit", "1", "--workers", "1", "--no-radar-c", "--out-dir", str(tmp_path / "out")]
    assert trial.main(argv, scout_factory=FakeScout, embedder_factory=_exploding_factory) == 0
    first = (tmp_path / "out" / "style_trial_grounded_20261211T093000Z.json").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        trial.main(argv, scout_factory=FakeScout, embedder_factory=_exploding_factory)
    assert (tmp_path / "out" / "style_trial_grounded_20261211T093000Z.json").read_text(encoding="utf-8") == first


class _MeteredLLM:
    """Stands in for a real provider: answers, and meters through the module's hook."""

    def generate(self, prompt: str, grounded: bool = True) -> str:
        grounded_llm.record_llm_call("gemini", "fake-model", 100, 20)
        return '{"pacing": "Brisk"}'


def test_usage_is_captured_into_the_report_and_the_metering_hook_is_restored(tmp_path):
    source = tmp_path / "sample.json"
    source.write_text(json.dumps(SAMPLE), encoding="utf-8")
    hooks_before = (grounded_llm.record_llm_call, scout_utils.record_llm_call)
    code = trial.main(
        [str(source), "--limit", "1", "--no-radar-c", "--out-dir", str(tmp_path / "out")],
        scout_factory=lambda: StyleScout(api_key="fake-key", llm=_MeteredLLM()),
        embedder_factory=_exploding_factory,
    )
    assert code == 0
    assert (grounded_llm.record_llm_call, scout_utils.record_llm_call) == hooks_before
    (report_path,) = (tmp_path / "out").glob("style_trial_grounded_*.json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["usage"] == [
        {"vendor": "gemini", "model": "fake-model", "calls": 8, "input_tokens": 800, "output_tokens": 160}
    ]


def test_metering_hook_is_restored_when_the_run_raises():
    hooks_before = (grounded_llm.record_llm_call, scout_utils.record_llm_call)
    with pytest.raises(RuntimeError, match="boom"), trial.capture_usage():
        assert grounded_llm.record_llm_call is not hooks_before[0]
        raise RuntimeError("boom")
    assert (grounded_llm.record_llm_call, scout_utils.record_llm_call) == hooks_before
