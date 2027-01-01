"""The run-level machinery: run_suite, the database swap, the enrichment stand-in, run params.

Every database step and the case runner are faked; MLflow is real, on a throwaway sqlite
store. Nothing here opens a database or calls a model.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents.genre_list import SEED_GENRES
from agentic_librarian.evals import money, runner, suite, terminal
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig, SpendLedger
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.rubrics import reads_section
from agentic_librarian.evals.snapshot import Manifest
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

TODAY = date(2031, 3, 10)
TEMPLATE_USER = UUID("00000000-0000-4000-8000-00000000a001")
SHIFT = 17
DEV_URL = "postgresql://u:p@localhost:5432/agentic_librarian"


def _case(*steps: dict, case_id: str = "case-one", reader: str = "cosy") -> Case:
    return Case.model_validate({"id": case_id, "reader": reader, "steps": list(steps)})


def _say(text: str, move: str = "recommend") -> dict:
    return {"say": text, "expect": {"move": move}}


def test_enrichment_queue_is_replaced_by_a_recorder_that_reports_success() -> None:
    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.mcp import server as mcp_server

    originals = (mcp_server.enqueue_enrichment, to_read_api.enqueue_enrichment)
    with pytest.raises(RuntimeError, match="boom"), suite.recording_enrichment() as recorder:
        assert mcp_server.enqueue_enrichment is recorder
        assert to_read_api.enqueue_enrichment is recorder
        assert recorder("work-1", user_id="user-1") is True
        assert to_read_api.enqueue_enrichment("work-2", user_id=None) is True
        assert recorder.calls == [("work-1", "user-1"), ("work-2", None)]
        raise RuntimeError("boom")
    assert (mcp_server.enqueue_enrichment, to_read_api.enqueue_enrichment) == originals


def test_a_new_series_order_question_of_a_run_never_reaches_the_real_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused later volume sends the model to look volume 1 up, and a new book of a new series queues that
    series' order question (ADR-119). With the queue's settings in the environment that queue is prod's."""
    from agentic_librarian.enrichment import new_series_order, tasks

    for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA"):
        monkeypatch.setenv(name, "https://prod.invalid")
    monkeypatch.setattr(tasks, "_client", _forbid("the Cloud Tasks client"))
    monkeypatch.setattr(new_series_order, "_series_of", lambda session, work_id: ["series-1"])
    undecided = type("Row", (), {"not_a_series": False, "decided_by": None})()
    monkeypatch.setattr(new_series_order.tool, "load_catalog", lambda session, named: _Catalog({"series-1": undecided}))
    monkeypatch.setattr(new_series_order, "_nothing_to_ask", lambda state: None)
    original = new_series_order.enqueue_series_order

    with suite.recording_enrichment() as recorder:
        queued = new_series_order.request_for_work(TEMPLATE_USER, db_manager=_Sessions(), user_id=TEMPLATE_USER)

    assert queued == 1 and recorder.series == [("series-1", str(TEMPLATE_USER))]
    assert new_series_order.enqueue_series_order is original


class _Catalog:
    def __init__(self, series: dict[str, Any]) -> None:
        self.series = series


class _Sessions:
    @contextmanager
    def get_session(self) -> Iterator[None]:
        yield None


def test_run_database_swaps_every_manager_and_restores_them_even_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    modules = [importlib.import_module(name) for name in suite.DB_MANAGER_MODULES]
    before = [m.db_manager for m in modules]
    run_url = "postgresql://u:p@localhost:5432/eval_run_x"

    disposed: list[bool] = []
    with pytest.raises(RuntimeError, match="boom"), suite.run_database(run_url) as manager:
        # Built before any case thread can race to build its own (and never dispose it).
        engine = manager._engine
        assert engine is not None
        monkeypatch.setattr(engine, "dispose", lambda: disposed.append(True))
        assert {id(m.db_manager) for m in modules} == {id(manager)}
        assert manager.engine is engine and manager.engine.url.database == "eval_run_x"
        assert manager.engine.hide_parameters is True and not manager.engine.echo
        assert os.environ["DATABASE_URL"] == run_url
        raise RuntimeError("boom")

    assert [m.db_manager for m in modules] == before
    assert os.environ["DATABASE_URL"] == DEV_URL
    assert disposed == [True]


def test_every_module_level_database_manager_is_swapped() -> None:
    src = Path(suite.__file__).resolve().parents[1]
    found = {
        ".".join(path.relative_to(src.parent).with_suffix("").parts)
        for path in src.rglob("*.py")
        if "def set_db_manager" in path.read_text(encoding="utf-8")
    }
    assert found == set(suite.DB_MANAGER_MODULES)


PROMPT_NAMES = (
    "analyst",
    "analyst_profile",
    "critic",
    "critic_verdict",
    "explorer",
    "librarian",
    "analyst_profile_genres",
    "critic_genres",
    "librarian_genres",
)
IDEAS_PROMPTS = (
    "librarian_ideas",
    "analyst_ideas",
    "explorer_ideas",
    # What CHAT_CYCLE_CRITIC and CHAT_FINDING_SCOUTS bring (GH #360): recorded on both sides, whichever is on.
    "librarian_ideas_critic",
    "critic_ideas",
    "analyst_ideas_words",
)  # what CHAT_IDEAS brings (GH #347)
NAMES = CatalogNames({"Heist": UUID(int=1)}, {"Heist": 3}, {"Fantasy": 4}, {"Dark": 2}, 9)


def test_prompt_params_carry_the_version_and_digest_of_every_chat_prompt() -> None:
    from agentic_librarian.agents.prompts import chat_prompt_versions

    expected = chat_prompt_versions()
    versions = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, NAMES)
    assert set(versions) == {*PROMPT_NAMES, *IDEAS_PROMPTS}
    params = suite.prompt_params({name: prompt for name, prompt in versions.items() if name not in IDEAS_PROMPTS})

    assert set(expected) == set(PROMPT_NAMES)
    assert params == {
        **{f"prompt.{n}.version": expected[n].version for n in PROMPT_NAMES},
        **{f"prompt.{n}.sha256": expected[n].sha256 for n in PROMPT_NAMES},
    }
    # A full digest, well inside MLflow's parameter value limit.
    from mlflow.utils.validation import MAX_PARAM_VAL_LENGTH

    assert all(len(params[f"prompt.{n}.sha256"]) == 64 < MAX_PARAM_VAL_LENGTH for n in PROMPT_NAMES)


def test_the_three_texts_of_the_ideas_switch_are_recorded_as_the_agents_get_them() -> None:
    """GH #347: a comparison names what each side ran with, and the Analyst's text holds the run's own catalog names."""
    import hashlib

    from agentic_librarian.agents.prompts import CHAT_PROMPTS, render_librarian
    from agentic_librarian.ideas import analyst, web

    versions = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, NAMES)

    assert versions["librarian_ideas"].text == render_librarian("adk", ideas=True) != versions["librarian"].text
    assert versions["analyst_ideas"].text == analyst.instructions(NAMES) and "Heist" in versions["analyst_ideas"].text
    assert versions["explorer_ideas"].text == CHAT_PROMPTS.load(web.PROMPT).render()
    for name in IDEAS_PROMPTS:
        assert versions[name].name == name and versions[name].version == CHAT_PROMPTS.load(name).version
        assert versions[name].sha256 == hashlib.sha256(versions[name].text.encode()).hexdigest()
    other = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, replace(NAMES, tropes={"Siege": UUID(int=2)}))
    assert other["analyst_ideas"].sha256 != versions["analyst_ideas"].sha256


def test_the_texts_of_the_critics_step_and_of_the_scouts_are_recorded_as_the_agents_get_them() -> None:
    """GH #360: the Critic's instruction, the Librarian's without a Critic of its own, and the Analyst's with search
    words. Each is the text the app sends, with the run's own catalog names where it has them."""
    from agentic_librarian.agents.prompts import CHAT_PROMPTS, render_librarian
    from agentic_librarian.ideas import analyst, critic

    versions = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, NAMES)

    assert versions["librarian_ideas_critic"].text == render_librarian("adk", ideas=True, cycle_critic=True)
    assert versions["librarian_ideas_critic"].text != versions["librarian_ideas"].text
    assert versions[critic.PROMPT].text == CHAT_PROMPTS.load(critic.PROMPT).render()
    words = versions["analyst_ideas_words"].text
    assert words == analyst.instructions(NAMES, with_words=True) and "Heist" in words and "search_words" in words
    assert words != versions["analyst_ideas"].text


def test_presence_of_what_the_scouts_need_is_recorded_and_never_its_value() -> None:
    params = suite.ambient_params({"HARDCOVER_API_KEY": "key-value-4411", "OPEN_LIBRARY_CONTACT": " "})
    assert params["scout_access.HARDCOVER_API_KEY"] == "set"
    assert params["scout_access.OPEN_LIBRARY_CONTACT"] == "(unset)"
    assert "key-value-4411" not in " ".join(map(str, params.values()))
    assert suite.ambient_params({})["scout_access.HARDCOVER_API_KEY"] == "(unset)"


def test_ambient_params_name_each_chat_switch_and_unset_reads_unset() -> None:
    for name in (
        "CHAT_CRITIC_VERDICT",
        "CHAT_EXPLORER_LIST",
        "CHAT_INTERACTIONS_API",
        "CHAT_READER_PROFILE",
        "CHAT_GENRE_SEARCH",
        "CHAT_SERIES_ORDER",
        "CHAT_IDEAS",
        "ANALYST_IDEAS_MODEL",
        "CHAT_CYCLE_CRITIC",
        "CRITIC_IDEAS_MODEL",
        "CHAT_FINDING_SCOUTS",
        "CRITIC_IDEAS_THINKING",
        "EXPLORER_IDEAS_THINKING",
    ):
        assert name in suite.AMBIENT_SETTINGS
        assert suite.ambient_params({})[f"env.{name}"] == suite.UNSET
        assert suite.ambient_params({name: "on"})[f"env.{name}"] == "on"


# --- run_suite --------------------------------------------------------------------------------


def _config() -> EvalConfig:
    return EvalConfig(
        name="test",
        models={"librarian": "m", "analyst": "m", "critic": "m", "explorer": "m"},
        repeats=2,
        workers=1,
        max_usd=5.0,
    )


def _prices_file(tmp_path: Path) -> Path:
    path = tmp_path / "prices.toml"
    path.write_text(
        'search_per_1000_usd = 14.0\nsearch_source = "https://x.invalid"\nsearch_read_on = 2026-12-15\n'
        '[models."m"]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\n'
        'source = "https://x.invalid"\nread_on = 2026-12-15\n',
        encoding="utf-8",
        # LF on every host: a test compares the recorded digest with the digest of these bytes,
        # and the recorded one reads CRLF as LF (config.crlf_to_lf).
        newline="\n",
    )
    return path


def _forbid(name: str) -> Any:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be called")

    return fail


def test_runner_refuses_a_non_eval_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setenv("LIBRARIAN_MODEL", "before")
    for name in ("clone_reader", "open_eval_conversation"):
        monkeypatch.setattr(runner, name, _forbid(name))
    for name in ("configure_tracing", "create_run_database", "run_database"):
        monkeypatch.setattr(suite, name, _forbid(name))
    cases = [_case(_say("one"))]

    # A template that is the dev database is refused before anything else happens.
    with pytest.raises(NotAnEvalDatabaseError):
        suite.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="agentic_librarian",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )

    # So is a run database that turns out to be the dev database, before the managers move.
    calls: list[tuple[str, bool]] = []
    real_guard = suite.assert_eval_database

    def url_checks_only(url: str, *, connect: bool = True) -> None:
        calls.append((url, connect))
        real_guard(url, connect=False)

    dropped: list[str] = []
    monkeypatch.setattr(suite, "assert_eval_database", url_checks_only)
    monkeypatch.setattr(suite, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date(2031, 3, 1)))
    monkeypatch.setattr(suite, "configure_tracing", lambda uri, experiment: "1")
    monkeypatch.setattr(suite, "create_run_database", lambda admin, template, run_id: DEV_URL)
    # migrate_run_database refuses this URL itself (its own test); here the guard must too.
    monkeypatch.setattr(suite, "migrate_run_database", lambda url: "head")
    monkeypatch.setattr(suite, "drop_run_database", lambda admin, name: dropped.append(name))
    monkeypatch.setattr(suite, "read_manifest", lambda url: _manifest())
    monkeypatch.setattr(suite, "_template_reader_counts", lambda url, users: {})
    monkeypatch.setattr(suite, "_template_vocabulary", lambda url: SEED_VOCABULARY)
    monkeypatch.setattr(suite, "_template_genres", lambda url: SEED_GENRES)
    monkeypatch.setattr(suite, "_template_names", lambda url: NAMES)
    monkeypatch.setattr(suite, "template_work_ids", lambda url: frozenset())

    with pytest.raises(NotAnEvalDatabaseError):
        suite.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )
    assert calls[-1] == (DEV_URL, True)
    assert os.environ["DATABASE_URL"] == DEV_URL
    assert os.environ["LIBRARIAN_MODEL"] == "before"
    # The database this repeat asked for is dropped; a name read back from a URL never is.
    assert len(dropped) == 1 and dropped[0].startswith("eval_run_")


def _manifest() -> Manifest:
    return Manifest(
        snapshot_id="20261215",
        taken_at="t",
        prod_alembic_revision="r",
        catalog_row_counts={},
        tables=(),
        columns={},
        absent_tables=(),
    )


def test_run_suite_refuses_when_a_template_reader_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(suite, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(
        suite, "_template_reader_ids", lambda url, emails: {"eval-template+cosy@example.invalid": TEMPLATE_USER}
    )
    monkeypatch.setattr(suite, "_seeded_on", lambda url: date(2031, 3, 1))
    monkeypatch.setattr(suite, "configure_tracing", _forbid("configure_tracing"))
    cases = [
        _case(_say("one")),
        _case(_say("two"), case_id="b", reader="hard_sf"),
        _case(_say("x"), case_id="c", reader="zz"),
    ]

    with pytest.raises(suite.MissingTemplateReaderError, match="hard_sf, zz"):
        suite.run_suite(
            _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )


def test_run_suite_refuses_over_budget_before_tracing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agentic_librarian.evals.config import OverBudgetError

    monkeypatch.setattr(suite, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(suite, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date(2031, 3, 1)))
    monkeypatch.setattr(suite, "read_manifest", lambda url: _manifest())
    monkeypatch.setattr(suite, "configure_tracing", _forbid("configure_tracing"))
    ledger = SpendLedger(tmp_path / "spend.json")
    ledger.add(59.99, "earlier", date.today())

    with pytest.raises(OverBudgetError):
        suite.run_suite(
            _config(),
            [_case(_say("one"))],
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=ledger,
        )


@pytest.fixture()
def mlflow_store(tmp_path: Path) -> Iterator[str]:
    """A throwaway tracking store, with MLflow's process-wide tracking settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    try:
        yield uri
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


@contextmanager
def _no_session(self: Any) -> Iterator[None]:
    yield None


class Suite:
    """run_suite with every database step and the case runner faked; MLflow is real (sqlite)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: str) -> None:
        import mlflow

        from agentic_librarian.api import to_read as to_read_api

        self.created: list[str] = []
        self.dropped: list[str] = []
        self.seen: list[dict] = []
        self.order: list[str] = []
        self.ledger = SpendLedger(tmp_path / "spend.json")
        self.tokens_per_case = 1_000_000
        self.turn_without_calls = False
        self.failed_early_case: str | None = None
        self.failed_early_cases: set[str] = set()
        self.unreadable_cases: set[str] = set()
        self.store = store
        self.tmp_path = tmp_path
        self.experiment = "runner-test"
        self.head = "abcdef123456"
        self.migrated: list[str] = []
        self.migrate_error: Exception | None = None
        self.conversation: tuple[str, str] | None = None
        # case id -> the record the faked runner returns for it, instead of a one-step record.
        self.records: dict[str, CaseRecord] = {}
        self.profile_reads: list[tuple[str, str]] = []

        def configure(uri: str, experiment: str) -> str:
            self.order.append("configure_tracing")
            # As configure_tracing does: without it evaluate pre-runs predict_fn once (a paid turn).
            os.environ["MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION"] = "true"
            mlflow.set_tracking_uri(store)
            if mlflow.get_experiment_by_name(experiment) is None:
                # Artifacts in the test's own directory, not ./mlruns.
                mlflow.create_experiment(experiment, artifact_location=(tmp_path / "artifacts").as_uri())
            return mlflow.set_experiment(experiment).experiment_id

        real_prompt_versions = suite.prompt_versions

        def prompt_versions(vocabulary: Any, genre_tags: Any, names: Any) -> dict[str, Any]:
            self.order.append("prompt_versions")
            self.vocabulary_seen = vocabulary
            return real_prompt_versions(vocabulary, genre_tags, names)

        def fake_run_case(case: Case, **kwargs: Any) -> CaseRecord:
            from agentic_librarian.evals.records import ModelCall

            self.order.append("run_case")
            self.seen.append(
                {
                    "case": case.id,
                    **kwargs,
                    "database": os.environ["DATABASE_URL"],
                    "model": os.environ["LIBRARIAN_MODEL"],
                    "explorer_model": os.environ["GROUNDING_MODEL"],
                    "enqueue_is_recorder": isinstance(to_read_api.enqueue_enrichment, suite.EnrichmentRecorder),
                }
            )
            if case.id in self.records:
                return self.records[case.id]
            step = replace(runner._errored_step(case, "unused"), error=None, turn_id=str(uuid4()))
            if self.conversation is not None:
                step = replace(step, text=self.conversation[0], reply=self.conversation[1])
            if case.id == self.failed_early_case or case.id in self.failed_early_cases:
                step = replace(step, error="RuntimeError: the opener failed", error_kind="failed_before_model_call")
            elif case.id in self.unreadable_cases:
                step = replace(step, error="trace unreadable: gone", error_kind="trace_unreadable")
            elif not self.turn_without_calls:
                step = replace(step, model_calls=(ModelCall("Librarian", "m", None, self.tokens_per_case, 0, None),))
            return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))

        def guard(url: str, *, connect: bool = True) -> None:
            if "/eval_run_" in url:
                self.order.append("guard")

        def migrate(url: str) -> str:
            self.order.append("migrate_run_database")
            self.migrated.append(url)
            if self.migrate_error is not None:
                raise self.migrate_error
            return self.head

        monkeypatch.setattr(suite, "assert_eval_database", guard)
        monkeypatch.setattr(suite, "migrate_run_database", migrate)
        monkeypatch.setattr(
            suite, "_template_readers", lambda url, readers: ({"cosy": TEMPLATE_USER}, date.today().replace(day=1))
        )
        monkeypatch.setattr(suite, "read_manifest", lambda url: _manifest())
        monkeypatch.setattr(
            suite, "_template_reader_counts", lambda url, users: dict.fromkeys(sorted(users), (3, 1, 0))
        )
        monkeypatch.setattr(suite, "configure_tracing", configure)
        monkeypatch.setattr(suite, "prompt_versions", prompt_versions)
        self.vocabulary = SEED_VOCABULARY
        monkeypatch.setattr(suite, "_template_vocabulary", lambda url: self.vocabulary)
        self.genres: tuple[str, ...] = SEED_GENRES
        monkeypatch.setattr(suite, "_template_genres", lambda url: self.genres)
        monkeypatch.setattr(suite, "_template_names", lambda url: NAMES)
        monkeypatch.setattr(suite, "template_work_ids", lambda url: frozenset({"held-1", "held-2"}))
        self.series_data = (0, 0)
        monkeypatch.setattr(suite, "template_series_data", lambda url: self.series_data)
        monkeypatch.setattr(
            suite,
            "create_run_database",
            lambda admin, template, run_id: (
                self.order.append("create_run_database")
                or self.created.append(run_id)
                or f"postgresql://u:p@localhost:5432/eval_run_{run_id}"
            ),
        )
        monkeypatch.setattr(suite, "drop_run_database", lambda admin, name: self.dropped.append(name))
        monkeypatch.setattr(suite, "run_case", fake_run_case)
        monkeypatch.setattr(suite, "_git_state", lambda: ("abc123", False))
        self.usage_rows: list[tuple[str, int, int, int]] = []
        monkeypatch.setattr(suite, "read_usage", lambda session: (self.usage_rows, 0))
        monkeypatch.setattr(suite._EvalDatabaseManager, "get_session", _no_session)

        def real_profile(template: str, key: str) -> str:
            # A real reader's profile is read from the template; here it is made up.
            self.profile_reads.append((template, key))
            return reads_section([("Made Up Book", f"Made Up Author {key}", 4)])

        monkeypatch.setattr(suite, "_real_reader_profile_loader", lambda admin_url: real_profile)

    def run(
        self,
        cases: list[Case],
        ledger: SpendLedger | None = None,
        in_flight: suite.InFlight | None = None,
        config: EvalConfig | None = None,
        **options: Any,
    ) -> list[str]:
        return suite.run_suite(
            config or _config(),
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri=self.store,
            experiment=self.experiment,
            prices_path=_prices_file(self.tmp_path),
            ledger=ledger or self.ledger,
            in_flight=in_flight,
            **options,
        )

    def runs(self) -> list[Any]:
        import mlflow

        experiment = mlflow.get_experiment_by_name(self.experiment)
        return mlflow.search_runs([experiment.experiment_id], output_format="list")


@pytest.fixture()
def faked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mlflow_store: str) -> Suite:
    return Suite(monkeypatch, tmp_path, mlflow_store)


TWO_CASES = [_case(_say("one"), case_id="a"), _case(_say("two"), case_id="b")]


def test_run_database_is_migrated_before_cases(faked: Suite) -> None:
    import mlflow

    run_ids = faked.run(TWO_CASES)

    after_create = faked.order[faked.order.index("create_run_database") :]
    assert after_create[:3] == ["create_run_database", "migrate_run_database", "guard"]
    assert after_create.index("run_case") > after_create.index("guard")
    # Every repeat migrates its own database, and that database only.
    assert faked.migrated == [f"postgresql://u:p@localhost:5432/eval_run_{r}" for r in faked.created]
    assert [mlflow.get_run(r).data.params["alembic_head"] for r in run_ids] == [faked.head, faked.head]


# --- a template with no series data (GH #300) ---------------------------------------------------

ABOUT_SERIES = [case.model_copy(update={"tags": ["series_order"]}) for case in TWO_CASES]


@pytest.mark.parametrize("held", [(0, 0), (900, 0), (0, 12)], ids=["no table or no row", "nobody decided", "no link"])
@pytest.mark.parametrize(
    ("switch", "cases", "refused"),
    [
        ("on", TWO_CASES, True),
        (" ON ", TWO_CASES, True),
        (None, ABOUT_SERIES, True),  # the base side: it would be paid for before the other is refused
        # Another comparison's full set holds the tagged cases too, and an older template does for it.
        (None, [*TWO_CASES, *ABOUT_SERIES[:1]], False),
        ("off", TWO_CASES, False),
    ],
)
def test_a_run_about_the_order_of_series_needs_a_template_with_series_data(
    faked: Suite, held: tuple[int, int], switch: str | None, cases: list[Case], refused: bool
) -> None:
    """On a template from before the series tables the rule never fires and no book can be judged: both sides
    would be paid for and read the same."""
    from agentic_librarian.evals.errors import EvalInputError

    faked.series_data = held
    settings = {} if switch is None else {"CHAT_SERIES_ORDER": switch}
    config = _config().model_copy(update={"settings": settings, "repeats": 1})
    cases = [case.model_copy(update={"id": f"c{n}"}) for n, case in enumerate(cases)]
    if not refused:
        assert len(faked.run(cases, config=config)) == 1
        return

    with pytest.raises(EvalInputError, match="eval_base_20261215") as raised:
        faked.run(cases, config=config)

    assert "db snapshot" in str(raised.value) and "db restore" in str(raised.value)
    assert faked.order == [] and faked.created == [] and faked.seen == []
    assert faked.ledger.pending(date.today()) == [] and faked.ledger.month_total(date.today()) == 0.0


def test_a_run_about_the_order_of_series_starts_on_a_template_that_has_the_data(faked: Suite) -> None:
    faked.series_data = (900, 12)
    config = _config().model_copy(update={"settings": {"CHAT_SERIES_ORDER": "on"}, "repeats": 1})
    assert len(faked.run(ABOUT_SERIES, config=config)) == 1


def test_the_two_sides_of_the_series_comparison_differ_in_the_switch_alone(
    faked: Suite, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run from the shipped configurations: the candidate's cases run with the rule and the base's without, both
    record it, and `compare` finds one change."""
    import mlflow

    from agentic_librarian.agents import switches
    from agentic_librarian.evals.compare import check_like_for_like
    from agentic_librarian.evals.config import load_config
    from agentic_librarian.evals.report import RepeatResult

    faked.series_data = (900, 12)
    seen: list[tuple[bool, bool]] = []
    faked_run_case = suite.run_case

    def spying(case: Case, **kwargs: Any) -> CaseRecord:
        seen.append((switches.reader_profile_on(), switches.series_order_on()))
        return faked_run_case(case, **kwargs)

    monkeypatch.setattr(suite, "run_case", spying)
    configs = Path(__file__).resolve().parents[2] / "evals" / "configs"
    sides = {}
    for name in ("reader-profile", "series-order"):
        config = _config().model_copy(update={"name": name, "settings": load_config(configs / f"{name}.toml").settings})
        run_ids = faked.run(ABOUT_SERIES, config=config, comparison="series-order-1")
        sides[name] = [
            RepeatResult(f"{name}{n}", mlflow.get_run(r).data.params, metrics={}, cases=())
            for n, r in enumerate(run_ids)
        ]
    each = len(ABOUT_SERIES) * _config().repeats
    assert seen == [(True, False)] * each + [(True, True)] * each
    assert "CHAT_SERIES_ORDER" not in os.environ

    base, candidate = sides["reader-profile"][0].params, sides["series-order"][0].params
    assert {
        key: (base.get(key), candidate.get(key)) for key in {*base, *candidate} if base.get(key) != candidate.get(key)
    } == {
        "config.name": ("reader-profile", "series-order"),
        "settings.CHAT_SERIES_ORDER": (None, "on"),
        "env.CHAT_SERIES_ORDER": (suite.UNSET, "on"),
    }
    warnings = check_like_for_like(sides["reader-profile"], sides["series-order"])
    assert len(warnings) == 3 and not any("not a one-change comparison" in warning for warning in warnings)


def test_a_template_ahead_of_the_tree_stops_the_run_before_any_case_and_before_any_spend(faked: Suite) -> None:
    from agentic_librarian.evals.errors import EvalInputError

    faked.migrate_error = EvalInputError("the run database is at revision zzz, ahead of this tree's head abc")

    with pytest.raises(EvalInputError, match="ahead of this tree"):
        faked.run(TWO_CASES)

    assert faked.seen == []
    assert len(faked.created) == 1 and faked.dropped == [f"eval_run_{faked.created[0]}"]
    assert faked.ledger.pending(date.today()) == [] and faked.ledger.month_total(date.today()) == 0.0


def test_suite_tags_each_run_and_trace(faked: Suite) -> None:
    import mlflow

    from agentic_librarian.evals.cases import case_set_hash

    run_ids = faked.run(TWO_CASES, comparison="critic-trial", role="candidate")

    for repeat, run_id in enumerate(run_ids, start=1):
        run = mlflow.get_run(run_id)
        assert {k: v for k, v in run.data.tags.items() if k.startswith("eval.")} == {
            "eval.config": "test",
            "eval.comparison": "critic-trial",
            "eval.role": "candidate",
            "eval.case_set": case_set_hash(TWO_CASES)[:12],
            "eval.git": "abc123",
        }
        assert run.data.tags["mlflow.note.content"].startswith(f"test, repeat {repeat} of 2: librarian m")
        traces = mlflow.search_traces(run_id=run_id, return_type="list")
        assert len(traces) == 2
        for trace in traces:
            tags = trace.info.tags
            assert tags["reader"] == "cosy" and tags["config"] == "test"
            assert tags["repeat"] == str(repeat) and tags["comparison"] == "critic-trial"


def test_without_a_comparison_the_run_and_traces_carry_no_comparison_tag(faked: Suite) -> None:
    import mlflow

    (run_id, _) = faked.run(TWO_CASES)

    assert "eval.comparison" not in mlflow.get_run(run_id).data.tags
    assert mlflow.get_run(run_id).data.tags["eval.role"] == "candidate"
    assert all("comparison" not in t.info.tags for t in mlflow.search_traces(run_id=run_id, return_type="list"))


def test_a_trace_carries_the_readable_conversation_and_nothing_else_does(
    faked: Suite, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real reader's conversation text stays in the local trace store: not on the terminal,
    not in a log record, not in a run tag, parameter or description."""
    import mlflow

    faked.conversation = ("zzq-reader-words", "zzq-librarian-words")
    caplog.set_level("DEBUG")
    cases = [_case(_say("x"), case_id="a", reader="reader_a")]

    run_ids = faked.run(cases)

    for run_id in run_ids:
        (trace,) = mlflow.search_traces(run_id=run_id, return_type="list")
        assert "zzq-reader-words" in trace.info.response_preview
        assert "zzq-librarian-words" in trace.info.response_preview
        assert "zzq-librarian-words" in trace.info.tags["eval.conversation"]
        data = mlflow.get_run(run_id).data
        assert trace.info.tags["reader"] == "reader_a"
        assert "zzq" not in repr((data.tags, data.params, data.metrics))
    out = capsys.readouterr()
    assert "zzq" not in out.out + out.err
    assert "zzq" not in caplog.text and all("zzq" not in record.getMessage() for record in caplog.records)


def test_a_run_records_the_analyst_prompt_with_the_run_databases_style_tags(faked: Suite) -> None:
    """The Analyst's text lists the database's approved tags (GH #220); a run records that text."""
    import hashlib

    import mlflow

    from agentic_librarian.agents import prompts
    from test.unit.test_chat_style_tags import _changed

    faked.vocabulary = _changed()
    run_id = faked.run(TWO_CASES)[0]

    recorded = mlflow.artifacts.download_artifacts(
        run_id=run_id, artifact_path="prompts/analyst.v1.md", dst_path=str(faked.tmp_path)
    )
    text = Path(recorded).read_bytes().decode("utf-8")
    assert text == prompts.analyst_instruction(faked.vocabulary)
    assert text != prompts.ANALYST_INSTRUCTION and "Wistful" in text and "Grim" not in text
    assert mlflow.get_run(run_id).data.params["prompt.analyst.sha256"] == hashlib.sha256(text.encode()).hexdigest()
    # The other prompts do not depend on the vocabulary.
    assert (
        mlflow.get_run(run_id).data.params["prompt.explorer.sha256"]
        == prompts.chat_prompt_versions()["explorer"].sha256
    )


def test_run_suite_runs_every_repeat_logs_the_run_and_restores_the_process(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    import importlib

    import mlflow

    from agentic_librarian.api import to_read as to_read_api

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setenv("LIBRARIAN_MODEL", "before")
    monkeypatch.delenv("GROUNDING_MODEL", raising=False)
    modules = [importlib.import_module(name) for name in suite.DB_MANAGER_MODULES]
    managers_before = [m.db_manager for m in modules]
    enqueue_before = to_read_api.enqueue_enrichment

    run_ids = faked.run(TWO_CASES)

    assert len(run_ids) == 2 and len(set(run_ids)) == 2
    assert len(faked.created) == 2 and faked.dropped == [f"eval_run_{r}" for r in faked.created]
    seen = faked.seen
    assert sorted(s["case"] for s in seen) == ["a", "a", "b", "b"]
    assert {s["database"] for s in seen} == {f"postgresql://u:p@localhost:5432/eval_run_{r}" for r in faked.created}
    assert all(s["model"] == "m" and s["explorer_model"] == "m" and s["enqueue_is_recorder"] for s in seen)
    assert all(s["template_users"] == {"cosy": TEMPLATE_USER} and s["today"] == date.today() for s in seen)
    assert {s["shift_days"] for s in seen} == {(date.today() - date.today().replace(day=1)).days}
    # Tracing is set up before the prompts (which import the mesh) and before any case.
    assert faked.order[0] == "configure_tracing" and faked.order[1] == "prompt_versions"

    run = mlflow.get_run(run_ids[0])
    params = run.data.params
    assert params["config.name"] == "test" and params["models.librarian"] == "m"
    assert params["git_revision"] == "abc123" and params["git_dirty"] == "False"
    assert params["snapshot_id"] == "20261215" and params["today"] == date.today().isoformat()
    assert len(params["case_set_hash"]) == 64
    # Every chat prompt's version and full digest, and its exact text as an artifact.
    import hashlib

    from agentic_librarian.agents.prompts import chat_prompt_versions

    versions = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, NAMES)
    assert {name: versions[name] for name in PROMPT_NAMES} == chat_prompt_versions()
    for run_id in run_ids:
        run_params = mlflow.get_run(run_id).data.params
        for name, prompt in versions.items():
            assert run_params[f"prompt.{name}.version"] == str(prompt.version)
            assert run_params[f"prompt.{name}.sha256"] == prompt.sha256
        files = {Path(a.path).name for a in mlflow.MlflowClient().list_artifacts(run_id, "prompts")}
        assert files == {f"{name}.v{prompt.version}.md" for name, prompt in versions.items()}
    librarian = versions["librarian"]
    local = mlflow.artifacts.download_artifacts(
        run_id=run_ids[0], artifact_path=f"prompts/librarian.v{librarian.version}.md", dst_path=str(faked.tmp_path)
    )
    data = Path(local).read_bytes()
    assert data == librarian.text.encode("utf-8")
    assert hashlib.sha256(data).hexdigest() == params["prompt.librarian.sha256"]
    # Two cases at 1M input tokens of a $1/M model, per repeat.
    assert run.data.metrics["measured_usd"] == pytest.approx(2.0)
    assert run.data.metrics["steps_calls_not_traced"] == 0
    assert run.data.metrics["steps_failed_before_model_call"] == 0
    assert faked.ledger.month_total(date.today()) == pytest.approx(4.0)

    assert [m.db_manager for m in modules] == managers_before
    assert os.environ["DATABASE_URL"] == DEV_URL and os.environ["LIBRARIAN_MODEL"] == "before"
    assert "GROUNDING_MODEL" not in os.environ
    assert to_read_api.enqueue_enrichment is enqueue_before


def test_run_parameters_pin_what_changes_behaviour_and_never_the_key(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    import hashlib

    import mlflow

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key-value")
    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", "45")
    monkeypatch.delenv("CHAT_HISTORY_SEED_LIMIT", raising=False)

    run_ids = faked.run(TWO_CASES)

    params = mlflow.get_run(run_ids[0]).data.params
    assert params["seeded_on"] == date.today().replace(day=1).isoformat()
    assert params["template"] == "eval_base_20261215"
    assert params["prices_sha256"] == hashlib.sha256(_prices_file(faked.tmp_path).read_bytes()).hexdigest()
    assert len(params["personas_sha256"]) == 64 and len(params["template_readers_sha256"]) == 64
    assert params["env.PITCH_COOLDOWN_DAYS"] == "45" and params["env.CHAT_HISTORY_SEED_LIMIT"] == "(unset)"
    for name in ("WEB_FALLBACK_MODE", "STYLE_SCOUT_MODE", "GROUNDED_TRANSPORT", "ADK_MAX_LLM_CALLS"):
        assert f"env.{name}" in params
    assert params["config.turn_timeout_seconds"] == "300.0"
    assert params["gemini_key.source"] == "GEMINI_API_KEY"
    assert params["gemini_key.sha256_8"] == hashlib.sha256(b"secret-key-value").hexdigest()[:8]
    assert "secret-key-value" not in str(params)


def test_run_suite_reports_each_runs_experiment_for_links(faked: Suite) -> None:
    import mlflow

    experiments: dict[str, str] = {}

    run_ids = faked.run(TWO_CASES, experiment_ids=experiments)

    assert set(experiments) == set(run_ids)
    assert all(experiments[r] == mlflow.get_run(r).info.experiment_id for r in run_ids)


def test_a_run_with_a_chat_switch_on_records_other_params_than_a_run_without(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    """Through run_suite: the switch's env param is "on" in one run and "(unset)" in the other."""
    import mlflow

    monkeypatch.setenv("CHAT_EXPLORER_LIST", "on")
    on = mlflow.get_run(faked.run(TWO_CASES)[0]).data.params
    monkeypatch.delenv("CHAT_EXPLORER_LIST")
    off = mlflow.get_run(faked.run(TWO_CASES)[0]).data.params

    assert on["env.CHAT_EXPLORER_LIST"] == "on" and off["env.CHAT_EXPLORER_LIST"] == suite.UNSET
    differing = {key for key in set(on) | set(off) if on.get(key) != off.get(key)}
    assert "env.CHAT_EXPLORER_LIST" in differing


def test_a_configuration_with_the_reader_profile_switch_runs_with_it_records_it_and_restores(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    """GH #258 through run_suite: the cases run with the switch on, the run records it both as
    the configuration's setting and as what the environment held, and it is unset afterwards."""
    import mlflow

    from agentic_librarian.agents import switches

    seen: list[bool] = []
    faked_run_case = suite.run_case

    def spying(case: Case, **kwargs: Any) -> CaseRecord:
        seen.append(switches.reader_profile_on())
        return faked_run_case(case, **kwargs)

    monkeypatch.setattr(suite, "run_case", spying)
    candidate = _config().model_copy(update={"name": "reader-profile", "settings": {"CHAT_READER_PROFILE": "on"}})

    on_runs = [mlflow.get_run(r).data for r in faked.run(TWO_CASES, config=candidate)]

    assert seen == [True] * (len(TWO_CASES) * candidate.repeats)
    for run in on_runs:
        assert run.params["settings.CHAT_READER_PROFILE"] == "on"
        assert run.params["env.CHAT_READER_PROFILE"] == "on"
        assert run.tags["eval.config"] == "reader-profile"
    assert "CHAT_READER_PROFILE" not in os.environ

    seen.clear()
    off_runs = [mlflow.get_run(r).data for r in faked.run(TWO_CASES)]

    assert seen == [False] * (len(TWO_CASES) * _config().repeats)
    for run in off_runs:
        assert "settings.CHAT_READER_PROFILE" not in run.params
        assert run.params["env.CHAT_READER_PROFILE"] == suite.UNSET


def test_the_two_sides_of_the_ideas_comparison_differ_in_its_two_settings_alone(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    """GH #347 through run_suite, with the shipped configurations: the cases of one side alone search by ideas, the calls
    code makes behind the tool are written down on BOTH sides (so neither side's cost can miss them), and each case is told
    what the catalog held before the run."""
    import mlflow

    from agentic_librarian.agents import helpers, switches
    from agentic_librarian.evals.compare import check_like_for_like
    from agentic_librarian.evals.config import load_config
    from agentic_librarian.evals.report import RepeatResult

    seen: list[tuple[bool, bool, str | None, frozenset[str]]] = []
    real_provider, faked_run_case = helpers._registered, suite.run_case
    faked.series_data = (900, 12)  # production refuses later volumes, so both sides need a template that can tell them

    def spying(case: Case, **kwargs: Any) -> CaseRecord:
        recorded = helpers._registered is not real_provider
        assert switches.series_order_on() is True
        seen.append((switches.ideas_on(), recorded, os.environ.get("ANALYST_IDEAS_MODEL"), kwargs["catalog"]))
        return faked_run_case(case, **kwargs)

    monkeypatch.setattr(suite, "run_case", spying)
    configs = Path(__file__).resolve().parents[2] / "evals" / "configs"
    model = "m"  # the one that the made-up prices file knows
    sides = {}
    for name, role in (("series-order", "base"), ("ideas", "candidate")):
        settings = dict(load_config(configs / f"{name}.toml").settings)
        if "ANALYST_IDEAS_MODEL" in settings:
            settings["ANALYST_IDEAS_MODEL"] = model
        config = _config().model_copy(update={"name": name, "settings": settings})
        run_ids = faked.run(TWO_CASES, config=config, role=role, comparison="ideas-1")
        sides[role] = [mlflow.get_run(r).data for r in run_ids]
    base, candidate = sides["base"][0].params, sides["candidate"][0].params

    each, held = len(TWO_CASES) * _config().repeats, frozenset({"held-1", "held-2"})
    assert seen == [(False, True, None, held)] * each + [(True, True, model, held)] * each
    assert helpers._registered is real_provider  # and taken away again
    assert not {"CHAT_IDEAS", "ANALYST_IDEAS_MODEL"} & set(os.environ)
    assert {
        key: (base.get(key), candidate.get(key)) for key in {*base, *candidate} if base.get(key) != candidate.get(key)
    } == {
        "config.name": ("series-order", "ideas"),
        "settings.CHAT_IDEAS": (None, "on"),
        "env.CHAT_IDEAS": (suite.UNSET, "on"),
        "settings.ANALYST_IDEAS_MODEL": (None, model),
        "env.ANALYST_IDEAS_MODEL": (suite.UNSET, model),
    }

    def repeats(role: str) -> list[RepeatResult]:
        return [
            RepeatResult(f"{role}-{n}", dict(data.params), {}, (), experiment_id="1")
            for n, data in enumerate(sides[role])
        ]

    check_like_for_like(repeats("base"), repeats("candidate"))


def test_the_two_sides_of_the_genre_search_comparison_differ_in_its_switch_alone(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    """GH #334 through run_suite, with the shipped configurations' settings: the cases run with
    genre search on or off as configured, both runs record the Analyst's text with the template's
    own genres, and `compare` finds one change between them."""
    import mlflow

    from agentic_librarian.agents import switches
    from agentic_librarian.agents.prompts import chat_prompt_versions
    from agentic_librarian.evals.compare import check_like_for_like
    from agentic_librarian.evals.config import load_config
    from agentic_librarian.evals.report import RepeatResult

    faked.genres = ("Cryptids", "History")
    seen: list[tuple[bool, bool]] = []
    faked_run_case = suite.run_case

    def spying(case: Case, **kwargs: Any) -> CaseRecord:
        seen.append((switches.reader_profile_on(), switches.genre_search_on()))
        return faked_run_case(case, **kwargs)

    monkeypatch.setattr(suite, "run_case", spying)
    configs = Path(__file__).resolve().parents[2] / "evals" / "configs"
    sides = {}
    for name, role in (("reader-profile", "base"), ("genre-search", "candidate")):
        shipped = load_config(configs / f"{name}.toml")
        config = _config().model_copy(update={"name": name, "settings": shipped.settings})
        run_ids = faked.run(TWO_CASES, config=config, role=role, comparison="genre-search-1")
        sides[role] = [mlflow.get_run(r).data for r in run_ids]
    base, candidate = sides["base"][0].params, sides["candidate"][0].params

    each = len(TWO_CASES) * _config().repeats
    assert seen == [(True, False)] * each + [(True, True)] * each
    assert "CHAT_GENRE_SEARCH" not in os.environ and "CHAT_READER_PROFILE" not in os.environ

    text = chat_prompt_versions(SEED_VOCABULARY, ("Cryptids", "History"))["analyst_profile_genres"]
    assert text.sha256 != chat_prompt_versions()["analyst_profile_genres"].sha256
    for params in (base, candidate):
        assert params["prompt.analyst_profile_genres.sha256"] == text.sha256
    assert {
        key: (base.get(key), candidate.get(key)) for key in {*base, *candidate} if base.get(key) != candidate.get(key)
    } == {
        "config.name": ("reader-profile", "genre-search"),
        "settings.CHAT_GENRE_SEARCH": (None, "on"),
        "env.CHAT_GENRE_SEARCH": (suite.UNSET, "on"),
    }

    def repeats(role: str) -> list[RepeatResult]:
        return [RepeatResult(f"{role}{n}", data.params, metrics={}, cases=()) for n, data in enumerate(sides[role])]

    warnings = check_like_for_like(repeats("base"), repeats("candidate"))
    assert len(warnings) == 3 and not any("not a one-change comparison" in warning for warning in warnings)


def test_turns_with_no_recorded_model_calls_are_charged_and_stop_the_run(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.config import load_prices, step_estimate_usd

    faked.turn_without_calls = True
    faked.failed_early_case = "b"  # its turn failed before any model call; a's calls were lost

    with pytest.raises(suite.UnmeasuredCallsError) as raised:
        faked.run(TWO_CASES)

    message = str(raised.value)
    assert "1 message steps ran with no model call in the trace (cases: a)" in message
    assert "1 message steps failed before their first model call (cases: b)" in message

    # Repeat 1 finished, was cleaned up and charged; repeat 2 never started.
    assert len(faked.created) == 1 and len(faked.dropped) == 1
    assert sorted(s["case"] for s in faked.seen) == ["a", "b"]
    prices = load_prices(_prices_file(faked.tmp_path))
    estimate = sum(step_estimate_usd(c.steps[0], _config(), prices) for c in TWO_CASES)
    assert estimate > 0
    assert faked.ledger.month_total(date.today()) == pytest.approx(estimate)
    (run,) = faked.runs()
    assert run.data.metrics["steps_calls_not_traced"] == 1
    assert run.data.metrics["steps_failed_before_model_call"] == 1
    assert run.data.metrics["measured_usd"] == pytest.approx(estimate)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("no model call in the trace (cases: a)" in w for w in warnings)
    assert any("failed before their first model call (cases: b)" in w for w in warnings)


MESSAGE_KINDS = (
    "failed_before_model_call",
    "failed_during_turn",
    "timed_out",
    "call_ceiling",
    "trace_unreadable",
    "not_run",
)
SIX_CASES = [_case(_say(f"message {n}"), case_id=f"case-{n}") for n in range(6)]


def test_a_few_steps_that_failed_before_a_model_call_are_charged_but_do_not_stop_the_run(faked: Suite) -> None:
    faked.tokens_per_case = 300_000
    faked.failed_early_cases = {"case-0"}  # 1 of 6 message steps: under the 20% line

    run_ids = faked.run(SIX_CASES)

    assert len(run_ids) == 2 and len(faked.dropped) == 2
    for run in faked.runs():
        assert run.data.metrics["steps_failed_before_model_call"] == 1
        assert run.data.metrics["message_steps"] == 6
        assert run.data.metrics["steps_errored_failed_before_model_call"] == 1
        # Errored-step metrics are about message steps; a press is not one, so no metric for it.
        assert "steps_errored_press_failed" not in run.data.metrics
        assert {k for k in run.data.metrics if k.startswith("steps_errored_")} == {
            f"steps_errored_{kind}" for kind in MESSAGE_KINDS
        }


def test_more_than_a_fifth_of_a_repeats_steps_errored_stops_the_run_after_it(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    caplog.set_level(logging.INFO, logger=TERMINAL_LOGGER)
    faked.tokens_per_case = 300_000
    faked.failed_early_cases = {"case-0", "case-1"}  # 2 of 6: past the 20% line

    with pytest.raises(suite.TooManyErroredStepsError, match="2 of 6 message steps"):
        faked.run(SIX_CASES)

    (run,) = faked.runs()
    assert len(faked.created) == 1 and len(faked.dropped) == 1
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert any(run.info.run_id in line for line in said)


def test_an_unreadable_trace_has_its_own_count_metric_and_terminal_line(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.config import load_prices, step_estimate_usd
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    faked.tokens_per_case = 300_000
    faked.unreadable_cases = {"case-0"}

    faked.run(SIX_CASES)

    run = faked.runs()[0]
    assert run.data.metrics["steps_trace_unreadable"] == 1
    assert run.data.metrics["steps_calls_not_traced"] == 0
    assert run.data.metrics["steps_failed_before_model_call"] == 0
    prices = load_prices(_prices_file(faked.tmp_path))
    estimate = step_estimate_usd(SIX_CASES[0].steps[0], _config(), prices)
    assert run.data.metrics["measured_usd"] == pytest.approx(1.5 + estimate)
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert "1 message steps whose trace could not be read (cases: case-0); charged at the estimate" in said


def test_a_repeat_that_overruns_its_estimate_stops_the_next(faked: Suite) -> None:
    from agentic_librarian.evals.config import OverBudgetError

    # $2.45 a case: $4.90 in repeat 1, under the $5 cap, leaving less than repeat 2's estimate.
    faked.tokens_per_case = 2_450_000

    with pytest.raises(OverBudgetError, match="already spent by this run"):
        faked.run(TWO_CASES)

    assert len(faked.created) == 1 and len(faked.dropped) == 1
    assert faked.ledger.month_total(date.today()) == pytest.approx(4.9)


def test_once_a_repeat_has_spent_past_the_cap_no_new_case_starts_and_the_run_stops(faked: Suite) -> None:
    from agentic_librarian.evals.config import OverBudgetError
    from agentic_librarian.evals.records import NOT_RUN

    faked.tokens_per_case = 6_000_000  # $6 for the first case against a $5 cap
    cases = [*TWO_CASES, _case(_say("three"), case_id="c")]

    with pytest.raises(OverBudgetError, match=r"repeat 1 measured \$6.00"):
        faked.run(cases)

    # workers=1: the first case ran and passed the cap, so the other two never started.
    assert [s["case"] for s in faked.seen] == ["a"]
    assert len(faked.created) == 1 and len(faked.dropped) == 1
    assert faked.ledger.month_total(date.today()) == pytest.approx(6.0)
    assert faked.ledger.pending(date.today()) == []
    (run,) = faked.runs()
    assert run.data.metrics["measured_usd"] == pytest.approx(6.0)
    import mlflow

    traces = mlflow.search_traces(run_id=run.info.run_id, return_type="list")
    skipped = [
        CaseRecord.from_dict(t.data.spans[0].outputs)
        for t in traces
        if t.data.spans[0].outputs and t.data.spans[0].outputs["case_id"] != "a"
    ]
    assert sorted(r.case_id for r in skipped) == ["b", "c"]
    assert all(
        s.error_kind == NOT_RUN and s.error == f"not run: {suite.OVER_BUDGET_REASON}" for r in skipped for s in r.steps
    )


def test_each_charged_repeat_names_its_run_and_cost_on_the_terminal_even_when_the_run_stops(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    caplog.set_level(logging.INFO, logger=TERMINAL_LOGGER)
    faked.turn_without_calls = True  # repeat 1 is charged, then the run stops

    with pytest.raises(suite.UnmeasuredCallsError):
        faked.run(TWO_CASES)

    (run,) = faked.runs()
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    usd = run.data.metrics["measured_usd"]
    # Under a dollar the amount shows four decimals (GH #190): this one is $0.1756, not $0.18.
    assert f"repeat 1: MLflow run {run.info.run_id}, {money.usd(usd)} charged" in said


def test_usage_rows_the_traces_did_not_see_are_logged_and_warned_about(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    # Each case traced 1M input tokens of "m"; the usage table holds a model no trace saw.
    faked.usage_rows = [("m", 2_000_000, 0, 2), ("web-fallback-model", 5_000, 100, 2)]

    faked.run(TWO_CASES)

    run = faked.runs()[0]
    assert run.data.metrics["usage_table_models_over_traced"] == 1
    assert run.data.metrics["usage_table_input_tokens.web-fallback-model"] == 5_000
    assert run.data.metrics["traced_input_tokens.m"] == 2_000_000
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert any(line.startswith("1 model(s) show more tokens in the app's usage table") for line in said)
    assert not any("show fewer tokens" in line for line in said)


def test_records_that_hold_more_than_the_usage_table_are_warned_about_too(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    """GH #347: a call behind a tool that was counted twice would charge too much, and nobody would see it."""
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    faked.usage_rows = [("m", 1_000_000, 0, 1)]  # the records hold two such calls

    faked.run(TWO_CASES)

    assert faked.runs()[0].data.metrics["usage_table_models_under_traced"] == 1
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert any(
        line.startswith("1 model(s) show fewer tokens in the app's usage table") and "100%" in line for line in said
    )
    assert not any("show more tokens" in line for line in said)


def test_a_run_started_beside_a_pending_entry_says_so(faked: Suite, caplog: pytest.LogCaptureFixture) -> None:
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    faked.ledger.add_pending(1.25, "eval_run_other", date.today())

    faked.run(TWO_CASES)

    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert any(line.startswith("the ledger holds 1 pending entries from today ($1.25") for line in said)
    # The other run's entry is untouched: it still counts.
    assert [e["run"] for e in faked.ledger.pending(date.today())] == ["eval_run_other"]


def test_each_case_gets_the_configured_turn_timeout(faked: Suite) -> None:
    faked.run(TWO_CASES)
    assert {s["turn_timeout"] for s in faked.seen} == {_config().turn_timeout_seconds}


def test_a_prompt_attach_failure_stops_the_repeat_before_any_case_or_charge(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    def unreachable(*args: Any, **kwargs: Any) -> None:
        raise OSError("artifact store unreachable")

    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    monkeypatch.setattr(mlflow, "log_artifacts", unreachable)
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setenv("LIBRARIAN_MODEL", "before")
    managers_before = _managers()
    enqueue_before = to_read_api.enqueue_enrichment

    with pytest.raises(OSError, match="artifact store unreachable"):
        faked.run(TWO_CASES)

    assert faked.seen == []  # no case ran, so nothing was paid for
    assert faked.ledger.month_total(date.today()) == 0.0 and faked.ledger.pending(date.today()) == []
    assert len(faked.created) == 1 and faked.dropped == [f"eval_run_{faked.created[0]}"]
    assert _managers() == managers_before and to_read_api.enqueue_enrichment is enqueue_before
    assert os.environ["DATABASE_URL"] == DEV_URL and os.environ["LIBRARIAN_MODEL"] == "before"
    (run,) = faked.runs()
    assert run.info.status == "FAILED"
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert said == [f"could not attach the prompt texts to run {run.info.run_id} (OSError); stopping"]


class _BrokenLedger(SpendLedger):
    def settle(self, entry_id: str, usd: float, run: str, *, pending: bool = False) -> None:
        from agentic_librarian.evals.config import LedgerError

        raise LedgerError("disk full")


def test_a_ledger_failure_does_not_hide_the_evaluations_own_error(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    def broken_evaluate(**kwargs: Any) -> None:
        raise RuntimeError("evaluate broke")

    monkeypatch.setattr(mlflow.genai, "evaluate", broken_evaluate)

    with pytest.raises(RuntimeError, match="evaluate broke"):
        faked.run(TWO_CASES, ledger=_BrokenLedger(faked.tmp_path / "spend.json"))

    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert any("could not record" in r.getMessage() and "$0.00" in r.getMessage() for r in errors)
    assert len(faked.dropped) == 1


def test_a_ledger_failure_is_raised_when_nothing_else_failed(faked: Suite, caplog: pytest.LogCaptureFixture) -> None:
    from agentic_librarian.evals.config import LedgerError

    with pytest.raises(LedgerError, match="disk full"):
        faked.run(TWO_CASES, ledger=_BrokenLedger(faked.tmp_path / "spend.json"))
    assert len(faked.created) == 1 and len(faked.dropped) == 1
    # Two cases at $1 each: the amount the ledger missed is logged, so it can be added by hand.
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("$2.00" in e and "ledger" in e for e in errors)


def test_a_metrics_failure_after_the_ledger_write_loses_no_spend(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    def locked(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(mlflow, "log_metrics", locked)

    with pytest.raises(RuntimeError, match="database is locked"):
        faked.run(TWO_CASES)

    assert faked.ledger.month_total(date.today()) == pytest.approx(2.0)
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("$2.00" in e and "MLflow" in e for e in errors)
    assert len(faked.created) == 1 and len(faked.dropped) == 1


# --- stopping while cases are under way (Ctrl-C, or evaluate failing) ------------------------


def _paid_record(case: Case, tokens: int = 1_000_000) -> CaseRecord:
    from agentic_librarian.evals.records import ModelCall

    step = replace(
        runner._errored_step(case, "unused"),
        error=None,
        turn_id=str(uuid4()),
        model_calls=(ModelCall("Librarian", "m", None, tokens, 0, None),),
    )
    return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))


class _Interrupted:
    """evaluate stand-in: starts the first case in a worker thread, then raises like Ctrl-C."""

    def __init__(self, entered: threading.Event) -> None:
        self.entered = entered
        self.workers: list[threading.Thread] = []

    def __call__(self, *, data: list[dict], scorers: Any, predict_fn: Any) -> None:
        worker = threading.Thread(target=predict_fn, kwargs=data[0]["inputs"])
        self.workers.append(worker)
        worker.start()
        assert self.entered.wait(30)
        raise KeyboardInterrupt


def _managers() -> list[Any]:
    import importlib

    return [importlib.import_module(name).db_manager for name in suite.DB_MANAGER_MODULES]


def test_an_interrupt_waits_for_the_case_under_way_before_restoring_charging_or_dropping(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    import mlflow

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    before = _managers()
    entered = threading.Event()
    seen: dict[str, Any] = {}

    def case_under_way(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        stop = kwargs["stop"]
        # The suite asks every case to stop before it waits for them.
        assert stop.stopped.wait(30)
        seen["stop_reason"] = stop()
        seen["database"] = os.environ["DATABASE_URL"]
        seen["managers"] = _managers()
        seen["dropped"] = list(faked.dropped)
        seen["pending"] = [e["usd"] for e in faked.ledger.pending(date.today())]
        return _paid_record(case)

    monkeypatch.setattr(suite, "run_case", case_under_way)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)

    with pytest.raises(KeyboardInterrupt):
        faked.run(TWO_CASES)
    evaluate.workers[0].join(30)

    # While the case ran, nothing it depends on was taken away and nothing was charged yet.
    (created,) = faked.created
    assert seen["database"] == f"postgresql://u:p@localhost:5432/eval_run_{created}"
    assert all(now is not then for now, then in zip(seen["managers"], before, strict=True))
    # Only the repeat's pending entry, at its estimate: nothing measured was charged yet.
    assert seen["dropped"] == [] and len(seen["pending"]) == 1 and seen["pending"][0] > 0
    assert faked.ledger.pending(date.today()) == []
    assert seen["stop_reason"] == suite.STOPPED_REASON
    # Afterwards everything is back, the database is gone, and the case it waited for is paid for.
    assert _managers() == before and os.environ["DATABASE_URL"] == DEV_URL
    assert faked.dropped == [f"eval_run_{created}"]
    assert faked.ledger.month_total(date.today()) == pytest.approx(1.0)
    (run,) = faked.runs()
    assert run.data.metrics["measured_usd"] == pytest.approx(1.0)


def test_a_case_that_starts_after_the_stop_runs_no_step(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agentic_librarian.evals.config import load_prices
    from agentic_librarian.evals.records import NOT_RUN

    monkeypatch.setattr(suite, "run_case", _forbid("run_case"))
    case = _case(_say("one"), _say("two", "answer"))
    control = suite._RunControl(budget_usd=5.0)
    assert control.stop_and_wait(timeout=1) == 0

    predict_fn, records = suite._predict_fn(
        {case.id: case}, {"cosy": TEMPLATE_USER}, SHIFT, TODAY, control, _config(), load_prices(_prices_file(tmp_path))
    )
    out = predict_fn.__wrapped__(case.id) if hasattr(predict_fn, "__wrapped__") else predict_fn(case.id)

    (record,) = records
    assert out == record.to_dict()
    assert [(s.index, s.error_kind, s.turn_id) for s in record.steps] == [(1, NOT_RUN, None), (2, NOT_RUN, None)]
    assert all(s.error == f"not run: {suite.STOPPED_REASON}" for s in record.steps)


def test_cases_still_running_after_the_wait_leave_everything_in_place(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.evals.errors import CasesStillRunningError
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    before = _managers()
    enqueue_before = to_read_api.enqueue_enrichment
    entered, release = threading.Event(), threading.Event()

    def stuck_case(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        assert release.wait(30)
        return _paid_record(case)

    monkeypatch.setattr(suite, "run_case", stuck_case)
    monkeypatch.setattr(suite, "_stop_wait_seconds", lambda config: 0.01)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)

    try:
        with pytest.raises(CasesStillRunningError):
            faked.run(TWO_CASES)
        (created,) = faked.created
        name = f"eval_run_{created}"
        # Nothing restored, nothing dropped: the case still running keeps its database.
        assert os.environ["DATABASE_URL"] == f"postgresql://u:p@localhost:5432/{name}"
        assert all(now is not then for now, then in zip(_managers(), before, strict=True))
        assert isinstance(to_read_api.enqueue_enrichment, suite.EnrichmentRecorder)
        assert faked.dropped == []
        said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
        assert any(name in line and "1 case" in line and "db drop" in line for line in said)
        # Its spend is not lost: the repeat's pending entry stays in the ledger at the estimate.
        assert faked.ledger.month_total(date.today()) > 0
    finally:
        release.set()
        for worker in evaluate.workers:
            worker.join(30)
        import importlib

        for name_, manager in zip(suite.DB_MANAGER_MODULES, before, strict=True):
            importlib.import_module(name_).set_db_manager(manager)
        for module_name in suite._ENQUEUE_MODULES:
            importlib.import_module(module_name).enqueue_enrichment = enqueue_before


def test_keyboard_interrupt_escaping_run_suite_leaves_everything_in_place(
    monkeypatch: pytest.MonkeyPatch, faked: Suite
) -> None:
    import mlflow

    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.evals.errors import CasesStillRunningError

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    before = _managers()
    enqueue_before = to_read_api.enqueue_enrichment
    entered, release = threading.Event(), threading.Event()

    def stuck_case(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        assert release.wait(30)
        return _paid_record(case)

    def interrupted(*args: Any, **kwargs: Any) -> None:
        # Raised inside the cleanup's own call, outside every except the interrupt path has.
        raise KeyboardInterrupt

    monkeypatch.setattr(suite, "run_case", stuck_case)
    monkeypatch.setattr(suite, "_stop_wait_seconds", lambda config: 0.01)
    monkeypatch.setattr(suite.terminal, "cases_still_running", interrupted)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)

    try:
        with pytest.raises(KeyboardInterrupt) as escaped:
            faked.run(TWO_CASES)
        assert not isinstance(escaped.value, CasesStillRunningError)
        (created,) = faked.created
        name = f"eval_run_{created}"
        assert all(now is not then for now, then in zip(_managers(), before, strict=True))
        assert os.environ["DATABASE_URL"] == f"postgresql://u:p@localhost:5432/{name}"
        assert isinstance(to_read_api.enqueue_enrichment, suite.EnrichmentRecorder)
        assert faked.dropped == []
        (pending,) = faked.ledger.pending(date.today())
        assert pending["run"] == name and pending["usd"] > 0
    finally:
        release.set()
        for worker in evaluate.workers:
            worker.join(30)
        import importlib

        for name_, manager in zip(suite.DB_MANAGER_MODULES, before, strict=True):
            importlib.import_module(name_).set_db_manager(manager)
        for module_name in suite._ENQUEUE_MODULES:
            importlib.import_module(module_name).enqueue_enrichment = enqueue_before


class _Logging:
    """cli.run_logging around a test, with the process's streams and loggers put back afterwards."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        import logging

        from agentic_librarian.evals import cli

        monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")
        self.cli = cli
        self.real = (sys.stdout, sys.stderr)
        self.root, self.app = logging.getLogger(), logging.getLogger("agentic_librarian")
        self.saved = (self.root.handlers[:], self.root.level, self.app.handlers[:], self.app.level, self.app.propagate)

    def redirected(self) -> bool:
        return sys.stdout is not self.real[0] and sys.stderr is not self.real[1]

    def restore(self) -> None:
        stream = sys.stdout
        sys.stdout, sys.stderr = self.real
        self.root.handlers, self.app.handlers = self.saved[0], self.saved[2]
        self.root.setLevel(self.saved[1])
        self.app.setLevel(self.saved[3])
        self.app.propagate = self.saved[4]
        if stream is not self.real[0]:
            stream.close()


def test_the_terminal_stays_redirected_while_cases_are_still_in_flight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logs = _Logging(monkeypatch, tmp_path)
    busy = {"now": True}
    try:
        # Whatever leaves the block: the state decides, not the exception's type.
        with pytest.raises(RuntimeError), logs.cli.run_logging("t", held=lambda: busy["now"]) as log:
            raise RuntimeError("the tracking server went away")
        assert logs.redirected()
        print("late line from a case", flush=True)
        assert "late line from a case" in log.path.read_text(encoding="utf-8")
    finally:
        logs.restore()
    busy["now"] = False
    with pytest.raises(RuntimeError), logs.cli.run_logging("t", held=lambda: busy["now"]):
        raise RuntimeError("nothing in flight")
    assert not logs.redirected()


def _abandon_with(
    monkeypatch: pytest.MonkeyPatch,
    faked: Suite,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fault: Any,
) -> None:
    """Run a repeat whose one case outlives the wait while `fault` breaks the cleanup after it,
    and assert that nothing the case uses was taken away: managers, DATABASE_URL, enrichment
    stand-in, terminal redirection, run database; and that the operator was told."""
    import mlflow

    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    before = _managers()
    enqueue_before = to_read_api.enqueue_enrichment
    entered, release = threading.Event(), threading.Event()

    def stuck_case(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        assert release.wait(30)
        return _paid_record(case)

    monkeypatch.setattr(suite, "run_case", stuck_case)
    monkeypatch.setattr(suite, "_stop_wait_seconds", lambda config: 0.01)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)
    fault()
    logs = _Logging(monkeypatch, tmp_path)
    hold = suite.InFlight()
    try:
        with pytest.raises(BaseException), logs.cli.run_logging("t", held=hold) as log:  # noqa: B017 - any exit path
            faked.run(TWO_CASES, in_flight=hold)
        (created,) = faked.created
        name = f"eval_run_{created}"
        assert os.environ["DATABASE_URL"] == f"postgresql://u:p@localhost:5432/{name}"
        assert all(now is not then for now, then in zip(_managers(), before, strict=True))
        assert isinstance(to_read_api.enqueue_enrichment, suite.EnrichmentRecorder)
        assert logs.redirected()
        assert faked.dropped == []
        # The run log holds every record; the terminal logger's are the ones shown on the terminal.
        said = [line for line in log.path.read_text(encoding="utf-8").splitlines() if TERMINAL_LOGGER in line]
        assert any(name in line and "1 case" in line and "pending" in line and "redirect" in line for line in said)
    finally:
        logs.restore()
        release.set()
        for worker in evaluate.workers:
            worker.join(30)
        import importlib

        for module_name, manager in zip(suite.DB_MANAGER_MODULES, before, strict=True):
            importlib.import_module(module_name).set_db_manager(manager)
        for module_name in suite._ENQUEUE_MODULES:
            importlib.import_module(module_name).enqueue_enrichment = enqueue_before


def test_a_ledger_error_after_a_timed_out_wait_takes_nothing_away(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.config import LedgerError

    def fault() -> None:
        def broken(*args: Any, **kwargs: Any) -> Any:
            raise LedgerError("the spend ledger cannot be read (PermissionError)")

        real_wait = suite._RunControl.stop_and_wait

        def wait(self: Any, timeout: float) -> int:
            left = real_wait(self, timeout)
            # From here on, every ledger read and write fails (another process writing it).
            monkeypatch.setattr(faked.ledger, "pending", broken)
            monkeypatch.setattr(faked.ledger, "settle", broken)
            return left

        monkeypatch.setattr(suite._RunControl, "stop_and_wait", wait)

    _abandon_with(monkeypatch, faked, tmp_path, caplog, fault)


def test_a_further_interrupt_during_the_cleanup_takes_nothing_away(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def fault() -> None:
        def interrupted(*args: Any, **kwargs: Any) -> Any:
            raise KeyboardInterrupt

        real_wait = suite._RunControl.stop_and_wait

        def wait(self: Any, timeout: float) -> int:
            left = real_wait(self, timeout)
            monkeypatch.setattr(faked.ledger, "pending", interrupted)
            monkeypatch.setattr(faked.ledger, "settle", interrupted)
            return left

        monkeypatch.setattr(suite._RunControl, "stop_and_wait", wait)

    _abandon_with(monkeypatch, faked, tmp_path, caplog, fault)


def test_a_failing_end_run_takes_nothing_away(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow
    from mlflow.tracking import fluent

    real_end_run = fluent.end_run

    def fault() -> None:
        def unreachable(*args: Any, **kwargs: Any) -> None:
            raise ConnectionError("tracking server unreachable")

        monkeypatch.setattr(fluent, "end_run", unreachable)

    try:
        _abandon_with(monkeypatch, faked, tmp_path, caplog, fault)
    finally:
        monkeypatch.setattr(fluent, "end_run", real_end_run)
        while mlflow.active_run() is not None:
            mlflow.end_run()


def test_the_stop_says_how_many_cases_it_waits_for_and_for_how_long(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    entered = threading.Event()
    said_before_the_case_ended: list[str] = []

    def terminal_lines() -> list[str]:
        return [r.getMessage() for r in list(caplog.records) if r.name == TERMINAL_LOGGER]

    def case_under_way(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        assert kwargs["stop"].stopped.wait(30)
        # The switch is set first and the line follows it, so give the line a moment; the
        # wait cannot end while this case has not returned.
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not any(line.startswith("stopping:") for line in terminal_lines()):
            time.sleep(0.01)
        said_before_the_case_ended.extend(terminal_lines())
        return _paid_record(case)

    monkeypatch.setattr(suite, "run_case", case_under_way)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)

    with pytest.raises(KeyboardInterrupt):
        faked.run(TWO_CASES)
    evaluate.workers[0].join(30)

    waited = int(_config().turn_timeout_seconds + suite.STOP_MARGIN_SECONDS)
    assert any(
        line.startswith("stopping: waiting for 1 case(s) still under way")
        and f"{waited} s" in line
        and "do not press Ctrl-C again" in line
        for line in said_before_the_case_ended
    )


def test_an_interrupt_while_the_stop_is_announced_still_closes_the_door_to_new_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # MLflow cancels only the futures no worker has picked up; a worker that has picked one up
    # but not yet been admitted would otherwise start its case after everything was restored.
    control = suite._RunControl(budget_usd=1.0)
    assert control.enter() is None

    def interrupted(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(suite.terminal, "stopping", interrupted)

    with pytest.raises(KeyboardInterrupt):
        suite._wait_for_cases(control, _config(), [], {}, None, None, "pending", "eval_run_x", date(2026, 12, 15))  # type: ignore[arg-type]

    assert control.stopped.is_set()
    assert control.enter() == suite.STOPPED_REASON
    assert control.in_flight == 1


def test_a_second_interrupt_after_every_case_finished_cleans_up_normally(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    import mlflow

    from agentic_librarian.evals.terminal import TERMINAL_LOGGER

    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    before = _managers()
    entered = threading.Event()

    def quick(case: Case, **kwargs: Any) -> CaseRecord:
        entered.set()
        assert kwargs["stop"].stopped.wait(30)
        return _paid_record(case)

    monkeypatch.setattr(suite, "run_case", quick)
    evaluate = _Interrupted(entered)
    monkeypatch.setattr(mlflow.genai, "evaluate", evaluate)
    real_wait = suite._RunControl.stop_and_wait

    def wait(self: Any, timeout: float) -> int:
        left = real_wait(self, timeout)
        # As on Windows: the second Ctrl-C arrives once the wait has ended, all cases done.
        assert left == 0
        raise KeyboardInterrupt

    monkeypatch.setattr(suite._RunControl, "stop_and_wait", wait)

    with pytest.raises(KeyboardInterrupt):
        faked.run(TWO_CASES)
    evaluate.workers[0].join(30)

    assert _managers() == before and os.environ["DATABASE_URL"] == DEV_URL
    assert faked.dropped == [f"eval_run_{faked.created[0]}"]
    assert faked.ledger.pending(date.today()) == []
    assert faked.ledger.month_total(date.today()) == pytest.approx(1.0)
    said = [r.getMessage() for r in caplog.records if r.name == TERMINAL_LOGGER]
    assert not any("still running" in line for line in said)


@pytest.mark.parametrize("broken", ["start_run", "log_params"])
def test_a_repeat_that_failed_before_any_case_leaves_no_pending_entry(
    monkeypatch: pytest.MonkeyPatch, faked: Suite, broken: str
) -> None:
    import mlflow

    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionError("tracking server unreachable")

    monkeypatch.setattr(mlflow, broken, unreachable)

    with pytest.raises(ConnectionError):
        faked.run(TWO_CASES)

    assert faked.seen == []
    assert faked.ledger.pending(date.today()) == [] and faked.ledger.month_total(date.today()) == 0.0
    assert len(faked.dropped) == 1


def test_run_suite_refuses_an_empty_case_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("assert_eval_database", "_template_readers", "create_run_database", "configure_tracing"):
        monkeypatch.setattr(suite, name, _forbid(name))
    with pytest.raises(ValueError, match="no cases"):
        suite.run_suite(
            _config(),
            [],
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=_prices_file(tmp_path),
            ledger=SpendLedger(tmp_path / "spend.json"),
        )


def test_tracing_is_configured_before_anything_loads_adk_or_the_agents(tmp_path: Path) -> None:
    """Through the real entry point, `librarian-eval run`: everything cmd_run does first
    (loading cases, the plan, building the MLflow scorers, the run log) must leave ADK and the
    agents package unloaded until configure_tracing runs."""
    personas, cases = tmp_path / "personas", tmp_path / "cases"
    personas.mkdir()
    cases.mkdir()
    (personas / "cosy.toml").write_text(
        'key = "cosy"\ndescription = "d"\nlikes = []\ndislikes = []\nhistory = []\n', encoding="utf-8"
    )
    (cases / "one.toml").write_text(
        '[[case]]\nid = "a"\nreader = "cosy"\n[[case.steps]]\nsay = "hi"\n[case.steps.expect]\nmove = "answer"\n',
        encoding="utf-8",
    )
    config = tmp_path / "config.toml"
    config.write_text(
        'name = "t"\nmax_usd = 5.0\n[models]\nlibrarian = "m"\nanalyst = "m"\ncritic = "m"\nexplorer = "m"\n',
        encoding="utf-8",
    )
    code = """
import sys
from datetime import date
from agentic_librarian.evals import cli, suite

def configure(uri, experiment):
    loaded = sorted(m for m in sys.modules if m.startswith(("google.adk", "agentic_librarian.agents")))
    print("loaded before tracing:", loaded, file=sys.__stdout__, flush=True)
    sys.exit(3 if loaded else 0)

suite.assert_eval_database = lambda url, connect=True: None
suite._template_readers = lambda url, readers: ({"cosy": None}, date.today())
suite.read_manifest = lambda url: type("M", (), {"snapshot_id": "x"})()
suite._template_vocabulary = lambda url: None
suite._template_genres = lambda url: ()
suite.configure_tracing = configure
sys.exit(4 + cli.main(sys.argv[1:]))
"""
    home = tmp_path / "home"
    env = {
        **os.environ,
        "MLFLOW_TRACKING_URI": "sqlite:///unused.db",
        "EVAL_ADMIN_URL": "postgresql://u:p@localhost/postgres",
        # The ledger and the run log live under the home directory: keep them in the test's.
        "HOME": str(home),
        "USERPROFILE": str(home),
    }
    argv = [
        "run",
        "--config",
        str(config),
        "--template",
        "eval_base_x",
        "--personas-dir",
        str(personas),
        "--cases-dir",
        str(cases),
        "--prices",
        str(_prices_file(tmp_path)),
    ]
    done = subprocess.run(
        [sys.executable, "-c", code, *argv], capture_output=True, text=True, timeout=240, env=env, cwd=tmp_path
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "loaded before tracing: []" in done.stdout


# --- what reaches the terminal during `librarian-eval run` -----------------------------------


def test_an_exc_info_failure_in_charging_reaches_only_the_log_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    marker = "MARKER-TITLE-SUITE-5a71"
    monkeypatch.setattr(cli, "LOG_DIR", tmp_path / "logs")

    def broken_cost(*args: Any, **kwargs: Any) -> Any:
        raise ValueError(f"no price for a call about {marker}")

    monkeypatch.setattr(suite, "run_cost", broken_cost)
    ledger = SpendLedger(tmp_path / "spend.json")
    pending = ledger.add_pending(0.75, "eval_run_x", TODAY)
    with cli.run_logging("t"):
        cost = suite._charge(
            [],
            {},
            _config(),
            None,  # type: ignore[arg-type]
            ledger,
            "run123",
            TODAY,
            failed=True,
            pending=pending,
            estimate=0.75,
        )

    assert cost is None
    # The estimate stands in for the spend that could not be worked out.
    assert ledger.month_total(TODAY) == pytest.approx(0.75) and ledger.pending(TODAY) == []
    out = capsys.readouterr()
    assert marker not in out.out + out.err
    assert "could not work out the spend of run run123 (ValueError)" in out.err
    (log_file,) = (tmp_path / "logs").glob("*.log")
    text = log_file.read_text(encoding="utf-8")
    assert marker in text and "Traceback" in text


@pytest.mark.parametrize(("workers", "size"), [(1, 5), (2, 8), (6, 24)])
def test_the_run_databases_pool_grows_with_the_workers(workers: int, size: int) -> None:
    with suite.run_database("postgresql://u:p@localhost:5432/eval_run_x", workers) as manager:
        assert manager.engine.pool.size() == size
        assert manager.engine.pool._max_overflow == size  # noqa: SLF001


def test_the_template_vocabulary_raises_on_a_failed_load_and_disposes_the_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disposed: list[bool] = []

    class Engine:
        def dispose(self) -> None:
            disposed.append(True)

    monkeypatch.setattr(suite, "_engine", lambda url: Engine())

    class Boom:
        def __init__(self, engine: Any) -> None: ...
        def __enter__(self) -> Any:
            raise ConnectionError("no database")

        def __exit__(self, *exc: Any) -> None: ...

    monkeypatch.setattr(suite, "Session", Boom)
    with pytest.raises(ConnectionError):
        suite._template_vocabulary("postgresql://u:p@localhost/x")
    assert disposed == [True]


def test_the_template_vocabulary_refuses_one_with_no_approved_book_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import nullcontext

    from agentic_librarian.style_vocab import service
    from agentic_librarian.style_vocab.service import vocabulary_from_rows

    disposed: list[bool] = []
    engine = type("E", (), {"dispose": lambda self: disposed.append(True)})()
    monkeypatch.setattr(suite, "_engine", lambda url: engine)
    monkeypatch.setattr(suite, "Session", lambda e: nullcontext(object()))
    monkeypatch.setattr(service, "load_vocabulary", lambda session: vocabulary_from_rows([]))

    with pytest.raises(ValueError, match="no approved book style tag"):
        suite._template_vocabulary("postgresql://u:p@localhost/x")
    assert disposed == [True]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [([["History"]] * 5 + [["Cryptids"]] * 4, ("History",)), ([["History"]] * 4, None)],
    ids=["the template's own list", "no genre on enough works"],
)
def test_the_template_genres_are_read_from_the_template_or_refused_never_the_seed(
    monkeypatch: pytest.MonkeyPatch, rows: list[list[str]], expected: tuple[str, ...] | None
) -> None:
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    disposed: list[bool] = []
    opened: list[str] = []
    engine = type("E", (), {"dispose": lambda self: disposed.append(True)})()
    session = MagicMock()
    session.execute.return_value.scalars.return_value = rows
    monkeypatch.setattr(suite, "_engine", lambda url: opened.append(url) or engine)
    monkeypatch.setattr(suite, "Session", lambda e: nullcontext(session))

    if expected is None:
        with pytest.raises(ValueError, match="no genre is on 5 works"):
            suite._template_genres("postgresql://u:p@localhost/x")
    else:
        assert suite._template_genres("postgresql://u:p@localhost/x") == expected
    assert opened == ["postgresql://u:p@localhost/x"] and disposed == [True]


def test_the_persona_digest_does_not_depend_on_line_endings(tmp_path: Path) -> None:
    import hashlib

    lf, crlf = tmp_path / "lf", tmp_path / "crlf"
    lf.mkdir()
    crlf.mkdir()
    body = b'key = "cosy"\ndescription = "d"\n'
    (lf / "cosy.toml").write_bytes(body)
    (crlf / "cosy.toml").write_bytes(body.replace(b"\n", b"\r\n"))

    digest = suite._files_sha256([lf / "cosy.toml"])

    assert digest == suite._files_sha256([crlf / "cosy.toml"])
    # LF bytes go in unchanged: a digest recorded before the normalisation still matches.
    assert digest == hashlib.sha256(b"cosy.toml\0" + body + b"\0").hexdigest()


# --- the review evidence: what the judge will be given, written while the case runs ---------------

_PERSONA_TOML = """\
key = "cosy"
description = "Likes quiet, warm fantasy."
likes = ["found family"]
dislikes = ["gore"]

[[history]]
title = "Old Favourite"
author = "Some Author"
rating = 5
days_ago = 3
"""


def _personas_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "personas"
    directory.mkdir(exist_ok=True)
    (directory / "cosy.toml").write_text(_PERSONA_TOML, encoding="utf-8")
    return directory


def _rubrics_dir(tmp_path: Path) -> Path:
    """The shipped judge questions, their settings, and a stand-in for one that is given the reader's profile."""
    from agentic_librarian.evals.rubrics import DEFAULT_RUBRICS
    from test.unit import profile_rubric

    directory = tmp_path / "rubrics"
    profile_rubric.shipped_and_profile_rubrics(directory)
    (directory / "judge.toml").write_bytes((DEFAULT_RUBRICS / "judge.toml").read_bytes())
    return directory


def _evidence_cases() -> list[Case]:
    def rich(case_id: str, reader: str, holdout: bool = False) -> Case:
        return Case.model_validate(
            {
                "id": case_id,
                "reader": reader,
                "tags": ["holdout"] if holdout else [],
                "holdout": holdout,
                "steps": [
                    {"say": "Something cosy?", "expect": {"move": "recommend", "judge_note": "Offer a cosy fantasy."}},
                    {"press": "save", "pick": 1},
                    {"say": "Write me a poem", "expect": {"move": "decline"}},
                ],
            }
        )

    return [rich("persona-case", "cosy"), rich("real-case", "reader_a"), rich("held-case", "cosy", holdout=True)]


def _evidence_record(case: Case) -> CaseRecord:
    from agentic_librarian.evals.records import ModelCall, Pick, ReaderState, StepRecord

    empty = ReaderState(*(frozenset(),) * 6)
    picks = (
        Pick(
            "p1",
            "w1",
            "The Glass Orchard",
            0,
            "pitched",
            "A slow, warm fantasy about found family.",
            ("found family",),
            "Old Favourite",
            ("found family", "slow burn"),
            {"pace": ("slow",), "tone": ("warm",)},
            ("Fantasy",),
            authors=("Ann Writer",),
        ),
        Pick("p2", "w2", "Second Book", 1, "pitched", None, (), None, None, None, (), authors=()),
    )
    call = (ModelCall("Librarian", "m", None, 1000, 0, None),)

    def step(index: int, kind: str, text: str, reply: str | None, chosen: tuple[Pick, ...] = ()) -> StepRecord:
        return StepRecord(
            index,
            kind,
            str(uuid4()),
            text,
            reply,
            (),
            call,
            chosen,
            (),
            empty,
            empty,
            1.0,
            None,
            True,  # type: ignore[arg-type]
        )

    return CaseRecord(
        case.id,
        case.reader,
        (
            step(1, "message", "Something cosy?", "Here are two.\nBoth are gentle.", picks),
            step(2, "press", "press save on pick 1 of step 1", None),
            step(3, "message", "Write me a poem", "I only help with books."),
        ),
    )


class _Capture:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return '{"verdict": "yes", "reason": "fine"}'


async def _no_sleep(seconds: float) -> None:
    return None


def test_each_case_trace_carries_exactly_what_the_judge_pass_then_asks(
    faked: Suite, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The made-up cases run through run_suite; the judge pass then judges the stored traces. For
    every trace and rubric, the prompt rebuilt from the review_evidence span is byte-for-byte a
    prompt the judge pass sent, and the span marks every rubric the pass did not ask."""
    import mlflow

    from agentic_librarian.evals import evidence, judging
    from agentic_librarian.evals.rubrics import JudgeSettings, build_prompt, load_rubrics

    monkeypatch.delenv("JUDGE_REAL_READERS", raising=False)
    rubrics_dir = _rubrics_dir(tmp_path)
    cases = _evidence_cases()
    faked.records = {case.id: _evidence_record(case) for case in cases}
    personas = _personas_dir(tmp_path)

    run_ids = faked.run(cases, personas_dir=personas, rubrics_dir=rubrics_dir)

    rubrics = load_rubrics(rubrics_dir)
    client = _Capture()
    judging.judge_runs(
        run_ids,
        list(rubrics.values()),
        JudgeSettings(model="judge-model", min_interval_seconds=0.0),
        client,
        personas_dir=personas,
        real_profile=lambda template, key: reads_section([("Made Up Book", f"Made Up Author {key}", 4)]),
        sleep=_no_sleep,
    )

    from_spans: list[str] = []
    asked_names: set[tuple[str, str]] = set()
    for run_id in run_ids:
        for trace in mlflow.search_traces(run_id=run_id, return_type="list"):
            full = mlflow.get_trace(trace.info.trace_id)
            stored = evidence.evidence_of(full)
            assert stored is not None
            case_id = stored["case_id"]
            for name, rubric in rubrics.items():
                entry = stored["rubrics"][name]
                if entry["outcome"] == "judge":
                    from_spans.append(build_prompt(rubric, evidence.input_from_dict(entry["input"])))
                    asked_names.add((case_id, name))
    assert sorted(p.encode("utf-8") for p in from_spans) == sorted(p.encode("utf-8") for p in client.prompts)
    # Two repeats; the hold-out case is not asked the profile question, every other pair is.
    assert len(client.prompts) == 2 * (5 + 5 + 4)
    assert ("held-case", "suits_reader") not in asked_names and ("persona-case", "suits_reader") in asked_names
    # The real reader's profile was read once, from the run's template, before any case ran.
    assert faked.profile_reads == [("eval_base_20261215", "reader_a")]


def test_a_case_trace_has_readable_previews_and_one_evidence_span_under_the_case_span(
    faked: Suite, tmp_path: Path
) -> None:
    import mlflow

    from agentic_librarian.evals import evidence

    case = _evidence_cases()[0]
    faked.records = {case.id: _evidence_record(case)}

    (run_id, _) = faked.run([case], personas_dir=_personas_dir(tmp_path), rubrics_dir=_rubrics_dir(tmp_path))

    (listed,) = mlflow.search_traces(run_id=run_id, return_type="list")
    trace = mlflow.get_trace(listed.info.trace_id)
    assert (
        trace.info.request_preview == "**Case** persona-case · **reader** cosy · 3 steps\n\n**Reader:** Something cosy?"
    )
    assert trace.info.response_preview.startswith(
        "**Reader:** Something cosy?\n\n**Librarian:** Here are two. Both are gentle.\n\n"
        "1. **The Glass Orchard** by Ann Writer: A slow, warm fantasy about found family.\n2. **Second Book**"
    )
    root = next(span for span in trace.data.spans if span.parent_id is None)
    spans = [span for span in trace.data.spans if span.name == evidence.EVIDENCE_SPAN]
    assert len(spans) == 1 and spans[0].parent_id == root.span_id
    assert CaseRecord.from_dict(root.outputs) == faked.records[case.id]
    assert "Likes: found family" in spans[0].outputs["profile"]


def _case_trace_facts(run_id: str) -> dict[str, Any]:
    """What a case's trace and run promise apart from the evidence: record, previews, tag, state, cost."""
    import mlflow

    (listed,) = mlflow.search_traces(run_id=run_id, return_type="list")
    trace = mlflow.get_trace(listed.info.trace_id)
    root = next(span for span in trace.data.spans if span.parent_id is None)
    return {
        "record": CaseRecord.from_dict(root.outputs),
        "request_preview": trace.info.request_preview,
        "response_preview": trace.info.response_preview,
        "conversation": trace.info.tags.get("eval.conversation"),
        "state": str(trace.info.state),
        "measured_usd": mlflow.get_run(run_id).data.metrics["measured_usd"],
    }


def _broken_build(*args: Any, **kwargs: Any) -> dict:
    raise RuntimeError("zzq-secret-text")


def _broken_inside_the_span(built: Any) -> None:
    import mlflow

    from agentic_librarian.evals import evidence

    with mlflow.start_span(name=evidence.EVIDENCE_SPAN) as span:
        span.set_inputs({"case_id": built["case_id"]})
        raise RuntimeError("zzq-secret-text")


@pytest.mark.parametrize(
    ("target", "broken"),
    [("build_evidence", _broken_build), ("write_evidence_span", _broken_inside_the_span)],
    ids=["building-fails-before-the-span", "writing-fails-inside-the-span"],
)
def test_a_case_whose_evidence_fails_loses_only_the_evidence_and_logs_the_type_only(
    faked: Suite,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    target: str,
    broken: Callable[..., Any],
) -> None:
    """Everything else the case promises is as in a run whose evidence works: the record, both
    previews, the conversation tag, the trace state, the run's cost and the ledger's."""
    import mlflow

    from agentic_librarian.evals import evidence

    case = _evidence_cases()[0]
    faked.records = {case.id: _evidence_record(case)}
    personas = _personas_dir(tmp_path)
    control_ledger = SpendLedger(tmp_path / "control-spend.json")
    (control_run, _) = faked.run([case], personas_dir=personas, ledger=control_ledger)
    expected = _case_trace_facts(control_run)
    monkeypatch.setattr(evidence, target, broken)
    caplog.set_level("DEBUG")

    (run_id, _) = faked.run([case], personas_dir=personas)

    (listed,) = mlflow.search_traces(run_id=run_id, return_type="list")
    assert evidence.evidence_of(mlflow.get_trace(listed.info.trace_id)) is None
    assert _case_trace_facts(run_id) == expected
    assert expected["record"] == faked.records[case.id] and expected["conversation"]
    assert expected["state"].endswith("OK") and expected["measured_usd"] > 0
    assert faked.ledger.month_total(date.today()) == pytest.approx(control_ledger.month_total(date.today()))
    assert faked.ledger.pending(date.today()) == []
    assert "RuntimeError" in caplog.text and "zzq-secret-text" not in caplog.text


def test_a_kept_database_is_named_in_its_runs_params_on_the_terminal_and_to_the_caller(
    faked: Suite, caplog: pytest.LogCaptureFixture
) -> None:
    """GH #190: the first Claude smoke turn kept its database and recorded its name nowhere, so its usage rows could not
    be checked row by row. Names only; the URL (with its password) never."""
    import mlflow

    caplog.set_level(logging.INFO)
    kept: list[str] = []

    run_ids = faked.run(TWO_CASES, keep_database=True, kept_databases=kept)

    names = [f"eval_run_{r}" for r in faked.created]
    assert faked.dropped == []
    assert kept == names
    assert [mlflow.get_run(r).data.params[suite.KEPT_DATABASE_PARAM] for r in run_ids] == names
    said = [r.getMessage() for r in caplog.records if r.name == terminal.TERMINAL_LOGGER]
    for repeat, (name, run_id) in enumerate(zip(names, run_ids, strict=True), start=1):
        assert (
            f"repeat {repeat}: run database {name} kept for MLflow run {run_id}; check its usage rows with"
            f" `librarian-eval usage-rows {run_id}`"
        ) in said
    everything = " ".join(said) + repr([mlflow.get_run(r).data.params for r in run_ids])
    assert "u:p@" not in everything and "postgresql://" not in everything


def test_a_dropped_database_leaves_no_kept_name_anywhere(faked: Suite, caplog: pytest.LogCaptureFixture) -> None:
    import mlflow

    caplog.set_level(logging.INFO)
    kept: list[str] = []

    run_ids = faked.run(TWO_CASES, kept_databases=kept)

    assert kept == [] and len(faked.dropped) == 2
    assert all(suite.KEPT_DATABASE_PARAM not in mlflow.get_run(r).data.params for r in run_ids)
    assert not any("kept" in r.getMessage() for r in caplog.records if r.name == terminal.TERMINAL_LOGGER)
