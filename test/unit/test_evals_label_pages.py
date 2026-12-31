"""The reading pages for a queue asked book by book (GH #418), and the tags split so that each comes back whole.

No model is called and nothing leaves the machine: pages are built from made-up records and written under tmp_path.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agentic_librarian.evals import label_pages, labels, review, rubrics
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.constants import REPO_ROOT
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.rubrics import judge_input
from test.unit.idea_records import handed, search
from test.unit.test_evals_books_fit_idea import NAME, _case, _long_record, _record, _rubric
from test.unit.test_evals_scorers import pick, step

QUESTION = labels.OWNER_QUESTIONS[NAME]
SERVER = "http://127.0.0.1:5000"


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """One throwaway sqlite tracking store for the module, MLflow's process-wide settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    try:
        yield f"sqlite:///{(tmp_path_factory.mktemp('mlflow') / 'mlflow.db').as_posix()}"
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


@pytest.fixture()
def experiment(store: str, tmp_path: Path, request: pytest.FixtureRequest) -> str:
    """A fresh experiment in the module's store, set as the tracking target."""
    import mlflow

    mlflow.set_tracking_uri(store)
    return mlflow.create_experiment(request.node.name, artifact_location=(tmp_path / "artifacts").as_uri())


def _view(record: object, trace_id: str = "tr-0001") -> labels.BookView:
    data = judge_input(record, _case("recommend"), _rubric(), {}, "send")
    assert data is not None
    return labels.BookView(trace_id, NAME, data, rubrics.starred_book(trace_id, rubrics.asked_books(data)))


def _hostile_record() -> object:
    """Three books from one idea search; untrusted text in a reply and in every description."""
    ran = search(avoid=("gore",), books=(handed("a", 1), handed("b", 2), handed("c", 3)))
    picks = tuple(
        pick(
            i,
            n,
            authors=("Ada <i>Fenwick</i>",),
            description=f"Desc {i} <script>alert('{i}')</script> & more.",
            justification=f"Why <b>{i}</b>.",
        )
        for n, i in enumerate("abc")
    )
    return _record(
        step(
            1,
            text="Heists?\nWith <img src=x onerror=alert(1)>",
            reply="Here:\n<script>x()</script>",
            tool_calls=(ran,),
            picks=picks,
        )
    )


def _star_pick(view: labels.BookView) -> object:
    return next(p for s in view.data.steps for p in s.picks if p.book_id == view.star)


# --- the tags --------------------------------------------------------------------------------------------------------


def test_a_long_view_is_split_into_tags_none_reaching_the_limit_and_joining_them_gives_the_whole_view() -> None:
    # The shape GH #418 found cut: a step part longer than the 4,096 characters MLflow serves back.
    record = _long_record(6)
    record = replace(record, steps=(replace(record.steps[0], reply="A long reply.\n" + "y" * 9_000 + "\nEnd."),))
    view = _view(record)
    parts = labels.review_view_parts(_rubric(), view.data, view.star)
    limit = review.conversation_tag_limit()
    assert limit == 4096
    assert any(len(part) >= limit for part in parts)  # the test would have caught the cut

    values = labels.review_tag_values(parts)

    assert all(len(value) < limit for value in values)
    assert "".join(values) == "".join(parts)
    assert "\n\n".join(parts).count("y" * 9_000) == 1 and "".join(values).count("y" * 9_000) == 1
    assert not any(value.endswith(labels.VIEW_CUT_NOTE) for value in values)
    assert len(values) > len(parts)


@pytest.mark.parametrize("text", ["", "short", "a\nb\n" * 50, "x" * 25, "\n" * 30, "ab\n" + "z" * 40 + "\ncd"])
def test_split_keeps_every_character_in_order_and_lines_whole_where_it_can(text: str) -> None:
    pieces = labels.split_for_tags(text, 10)
    assert "".join(pieces) == text
    assert all(len(piece) < 10 for piece in pieces)
    assert all(piece for piece in pieces) or pieces == [""]


def test_split_refuses_a_limit_too_small_to_split_into_with_the_packages_own_error() -> None:
    with pytest.raises(EvalInputError, match="at least two characters"):
        labels.split_for_tags("abc", 1)


def test_split_breaks_after_a_line_not_inside_it() -> None:
    assert labels.split_for_tags("aaaa\nbbbb\ncccc", 11) == ["aaaa\nbbbb\n", "cccc"]


# --- one case's page -------------------------------------------------------------------------------------------------


def test_the_page_reads_in_order_question_case_steps_with_the_marked_book_highlighted_and_described_under_it() -> None:
    view = _view(_hostile_record())
    star = _star_pick(view)
    link = label_pages.answer_link(SERVER, "35", "rq-1", view.trace_id)

    page = label_pages.case_page(view, QUESTION, number=2, total=3, link=link, queue_name="label-x-books_fit_idea-tag")

    question_at = page.index(_html(QUESTION))
    case_at = page.index("c-fit")
    step_at = page.index("Step 1: this question is about this step")
    assert question_at < case_at < step_at
    # The marked book's block is highlighted and holds its found-for lines, its stored data and then its description.
    block = re.search(r'<article class="book star" id="star">(.*?)</article>', page, re.S)
    assert block is not None and page.count('class="book star"') == 1
    inside = block.group(1)
    for words in ("Found for", "Story elements", "To avoid", "gore", "Reasons sent", "Genres stored", "Tropes stored"):
        assert words in inside, words
    assert "Style stored" in inside and inside.index("Style stored") < inside.index("Description stored")
    assert _html(rubrics.description_text(star)) in inside and "<details>" not in inside
    assert labels.STAR in inside and "Your answer is about this book" in inside
    # The other books' descriptions are folded.
    assert page.count("<details><summary>Description stored</summary>") == 2
    # The links: the answer, the index, previous and next.
    assert f'href="{SERVER}/#/experiments/35/review-queue?selectedQueueId=rq-1&amp;selectedItemId=tr-0001"' in page
    assert 'href="index.html"' in page and 'href="case-01.html"' in page and 'href="case-03.html"' in page
    assert "View full trace" in page and "desktop" in page


def test_untrusted_text_comes_out_escaped_and_the_page_loads_nothing() -> None:
    page = label_pages.case_page(_view(_hostile_record()), QUESTION, number=1, total=1, link=None, queue_name="q")

    assert "<script" not in page.lower() and "<img" not in page.lower() and "<b>a</b>" not in page
    assert "&lt;script&gt;alert(&#x27;a&#x27;)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert not re.search(r"<[^>]*\s(src|srcset)=", page)  # no element loads anything
    assert re.findall(r"https?://", page) == []  # no link without a server, no fetch from elsewhere
    assert 'href="case-' not in page  # the only case: no previous, no next
    assert "prefers-color-scheme: dark" in page and 'name="viewport"' in page


def test_a_hostile_title_author_case_id_and_queue_name_come_out_escaped_on_the_page_and_the_index() -> None:
    record = _hostile_record()
    hostile = "<script>t()</script>\"'"
    first = replace(record.steps[0].picks[0], title=f"Title {hostile}", authors=(f"Author {hostile}",))
    record = replace(record, steps=(replace(record.steps[0], picks=(first, *record.steps[0].picks[1:])),))
    view = _view(record)
    view = replace(view, data=replace(view.data, case_id=f"case {hostile}"))
    queue = f"queue {hostile}"

    page = label_pages.case_page(view, QUESTION, number=1, total=1, link=None, queue_name=queue)
    index = label_pages.index_page([view], QUESTION, queue_name=queue, links={})

    for text in (page, index):
        assert "<script" not in text.lower()
        assert "&lt;script&gt;t()&lt;/script&gt;&quot;&#x27;" in text
    for words in ("Title &lt;script&gt;", "Author &lt;script&gt;", "case &lt;script&gt;", "queue &lt;script&gt;"):
        assert words in page, words
    assert "case &lt;script&gt;" in index and "queue &lt;script&gt;" in index


def test_the_page_holds_nothing_the_judge_answered() -> None:
    page = label_pages.case_page(_view(_hostile_record()), QUESTION, number=1, total=1, link=None, queue_name="q")
    for absent in ("verdict", "score", '"books"', "=yes", "=no", "reason:"):
        assert absent not in page.lower(), absent


def test_the_marked_book_of_a_long_case_is_shown_whole() -> None:
    view = _view(_long_record(6), "tr-2a0b82ca26f963d2ae307d937e5710fa")
    page = label_pages.case_page(view, QUESTION, number=1, total=1, link=None, queue_name="q")
    block = re.search(r'<article class="book star" id="star">(.*?)</article>', page, re.S)
    assert block is not None
    star = _star_pick(view)
    assert _html(rubrics.description_text(star)) in block.group(1)
    assert len(rubrics.description_text(star)) > 2_000


# --- the files -------------------------------------------------------------------------------------------------------


def test_the_pages_and_index_are_written_in_queue_order_and_an_older_longer_write_leaves_no_page(
    tmp_path: Path,
) -> None:
    views = [_view(_hostile_record(), f"tr-{n}") for n in range(3)]
    links = {v.trace_id: label_pages.answer_link(SERVER, "35", "rq-1", v.trace_id) for v in views}
    folder = label_pages.queue_folder("label-2026-12-30-critic-1-books_fit_idea-tag", "rq-1", tmp_path)
    folder.mkdir(parents=True)
    (folder / "case-07.html").write_text("old", encoding="utf-8")
    (folder / "notes.txt").write_text("mine", encoding="utf-8")

    index = label_pages.write_pages(folder, views, QUESTION, queue_name="label-q", links=links)

    assert index == folder / "index.html"
    assert folder.name == "label-2026-12-30-critic-1-books_fit_idea-tag-rq-1"
    assert sorted(p.name for p in folder.iterdir()) == [
        "case-01.html",
        "case-02.html",
        "case-03.html",
        "index.html",
        "notes.txt",
    ]
    text = index.read_text(encoding="utf-8")
    assert [text.index(f'href="case-0{n}.html"') for n in (1, 2, 3)] == sorted(
        text.index(f'href="case-0{n}.html"') for n in (1, 2, 3)
    )
    for view in views:
        assert f"selectedItemId={view.trace_id}" in text
    assert _html(QUESTION) in text and "<script" not in text.lower() and "verdict" not in text.lower()
    second = (folder / "case-02.html").read_text(encoding="utf-8")
    assert "selectedItemId=tr-1" in second and "case 2 of 3" in second


def test_no_page_is_ever_written_inside_the_repository_or_a_git_repository(tmp_path: Path) -> None:
    view = _view(_hostile_record())
    import shutil

    inside = REPO_ROOT / "evals" / "label-pages-should-not-exist"
    try:
        with pytest.raises(EvalInputError, match="never written inside"):
            label_pages.write_pages(inside, [view], QUESTION, queue_name="q", links={})
        assert not inside.exists()
    finally:
        shutil.rmtree(inside, ignore_errors=True)  # a broken guard must not leave reader text in the repository
    other = tmp_path / "another"
    (other / ".git").mkdir(parents=True)
    with pytest.raises(EvalInputError, match="git repository"):
        label_pages.write_pages(other / "pages", [view], QUESTION, queue_name="q", links={})
    assert not (other / "pages").exists()


def test_the_default_folder_is_under_the_evals_home_outside_the_repository() -> None:
    folder = label_pages.queue_folder("label-2026-12-30-critic-1-books_fit_idea-tag", "rq-69d0")
    assert folder.parent == Path.home() / ".shelfwright-eval" / "label-pages"
    assert folder.name == "label-2026-12-30-critic-1-books_fit_idea-tag-rq-69d0"
    assert REPO_ROOT.resolve() not in folder.resolve().parents
    assert label_pages.queue_folder("../../etc", "../x").name == "etc-..-x"


def test_queues_of_one_name_in_two_experiments_get_two_folders() -> None:
    name = "label-2026-12-30-critic-1-books_fit_idea-tag"
    assert label_pages.queue_folder(name, "rq-a") != label_pages.queue_folder(name, "rq-b")


@pytest.mark.parametrize(
    "order", [["tr-c", "tr-a", "tr-b"], ["tr-b", "tr-c", "tr-a"], ["tr-a", "tr-b", "tr-c", "tr-a"]]
)
def test_the_page_order_is_a_function_of_the_trace_ids_alone(order: list[str]) -> None:
    # Whatever order the sample chose them in (a rotation over the judge's verdicts), the pages come out the same.
    assert label_pages.page_order(order) == ["tr-a", "tr-b", "tr-c"]


def test_the_answer_link_never_carries_a_user_name_or_password_from_the_tracking_uri() -> None:
    for uri in ("http://ann:s3cret@h:5000", "http://ann@h:5000/", "https://:s3cret@h:5000"):
        link = label_pages.answer_link(uri, "1", "rq", "tr")
        assert link is not None and "ann" not in link and "s3cret" not in link and "@" not in link
        assert link.split("://", 1)[1].startswith("h:5000/#/experiments/1/review-queue")


def test_the_answer_link_needs_an_mlflow_server() -> None:
    assert label_pages.answer_link("sqlite:///x.db", "1", "rq", "tr") is None
    assert label_pages.answer_link("http://h:5000/", "1", "rq", "tr") == (
        "http://h:5000/#/experiments/1/review-queue?selectedQueueId=rq&selectedItemId=tr"
    )


def _html(text: str) -> str:
    from html import escape

    return escape(text)


# --- the command ------------------------------------------------------------------------------------------------------

JUDGE_MARK = "JUDGE-REASON-MARK"
_ANSWERS = {"yes": "yes", "no": "no", "cannot": "cannot_tell"}


def _judged_run(experiment: str, verdicts: tuple[str, ...] = ("no", "no"), long_first: bool = True) -> str:
    """One judged run: a case per verdict, each book of it judged so; the first case's reply is long when asked."""
    from test.unit.test_evals_judging import FakeClock, FakeJudge, _judge, _log_run

    pairs = []
    for n, verdict in enumerate(verdicts):
        case = Case.model_validate({**_case("recommend").model_dump(), "id": f"c-{n}-{verdict}"})
        record = _hostile_record()
        reply = ("z " * 3_000 if n == 0 and long_first else "Here.") + f" MARK-{verdict}-"
        pairs.append((case, replace(record, case_id=case.id, steps=(replace(record.steps[0], reply=reply),))))
    run_id = _log_run(experiment, pairs)
    clock = FakeClock()

    def answer(prompt: str) -> str:
        verdict = next(v for v in _ANSWERS if f"MARK-{v}-" in prompt)
        ids = prompt.rsplit("Book ids to answer for: ", 1)[1].split(", ")
        books = ", ".join(f'"{i.strip()}": "{_ANSWERS[verdict]}"' for i in ids)
        return '{"books": {' + books + '}, "verdict": "' + _ANSWERS[verdict] + '", "reason": "' + JUDGE_MARK + '"}'

    _judge([run_id], [_rubric()], FakeJudge(answer, clock), clock)
    return run_id


def _rubrics_dir(tmp_path: Path) -> Path:
    import shutil

    from test.unit.test_evals_judging import MODEL

    folder = tmp_path / "rubrics"
    folder.mkdir(exist_ok=True)
    shutil.copy(REPO_ROOT / "evals" / "rubrics" / f"{NAME}.v1.toml", folder)
    (folder / "judge.toml").write_text(f'model = "{MODEL}"\n', encoding="utf-8")
    return folder


def _page_traces(folder: Path) -> list[str]:
    """The trace of each page, in the index's order."""
    return re.findall(r'<span class="trace">([^<]+)</span>', (folder / "index.html").read_text(encoding="utf-8"))


def _pages(folder: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.iterdir())}


def _no_writes_to_mlflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every method of the tracking store that writes raises: a command run under it may only read."""
    from mlflow.store.tracking.sqlalchemy_store import SqlAlchemyStore

    writes = re.compile(
        r"(set|delete|create|update|log|add|remove|link|unlink|start|end|record|upsert|register|rename|restore|"
        r"finalize|attach|detach)_"
    )

    def refuse(name: str) -> object:
        def raise_(*_args: object, **_kwargs: object) -> None:
            raise AssertionError(f"MLflow was written to: {name}")

        return raise_

    for name in dir(SqlAlchemyStore):
        if writes.match(name):
            monkeypatch.setattr(SqlAlchemyStore, name, refuse(name))


def _mlflow_state(experiment: str, traces: list[str]) -> object:
    import mlflow
    from mlflow.genai.label_schemas import list_label_schemas
    from mlflow.genai.review_queues import list_review_queue_items, list_review_queues

    queues = list_review_queues(experiment_id=experiment)
    return (
        {t: dict(mlflow.get_trace(t).info.tags) for t in traces},
        {t: sorted(a.assessment_id for a in mlflow.get_trace(t).info.assessments) for t in traces},
        sorted((q.queue_id, q.name, tuple(q.schema_ids)) for q in queues),
        {q.queue_id: sorted(i.item_id for i in list_review_queue_items(q.queue_id)) for q in queues},
        sorted((s.name, s.instruction) for s in list_label_schemas(experiment)),
    )


def test_label_writes_the_pages_of_a_book_by_book_queue_and_pages_only_rewrites_them_touching_nothing_in_mlflow(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from mlflow.genai.review_queues import list_review_queue_items, list_review_queues

    from agentic_librarian.evals import cli

    run_id = _judged_run(experiment)
    pages_root = tmp_path / "home" / ".shelfwright-eval" / "label-pages"
    monkeypatch.setattr(label_pages, "PAGES_DIR", pages_root)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    rubrics_dir = _rubrics_dir(tmp_path)

    assert cli.main(["label", run_id, "--rubrics-dir", str(rubrics_dir), "--n", "5"]) == 0

    out = capsys.readouterr().out
    (queue,) = list_review_queues(experiment_id=experiment)
    queued = [item.item_id for item in list_review_queue_items(queue.queue_id)]
    folder = label_pages.queue_folder(queue.name, queue.queue_id, pages_root)
    assert queue.name.endswith(f"-{NAME}-tag") and len(queued) == 2
    assert queue.queue_id in folder.name
    assert f"Reading pages (2 cases): {folder / 'index.html'}" in out
    assert "Answer in MLflow" in out and "View full trace" in out and "desktop" in out
    assert "hover" not in out and "click it to copy" not in out
    pages = _pages(folder)
    assert list(pages) == ["case-01.html", "case-02.html", "index.html"]
    assert _page_traces(folder) == sorted(queued)
    for text in pages.values():
        assert JUDGE_MARK not in text and "<script" not in text.lower()
    for text in (pages["case-01.html"], pages["case-02.html"]):
        assert text.count('class="book star"') == 1
    assert "z " * 2_000 in pages["case-01.html"] + pages["case-02.html"]  # the long reply, whole
    for secret in ("c-0-no", "c-1-no", *queued, "Ada", "Desc a"):
        assert secret not in out

    # Rewriting the pages of the queue already made: the same pages, and not one write to MLflow.
    before = _mlflow_state(experiment, queued)
    for page in folder.iterdir():
        page.unlink()
    with monkeypatch.context() as guarded:
        _no_writes_to_mlflow(guarded)
        assert cli.main(["label", run_id, "--rubrics-dir", str(rubrics_dir), "--pages-only"]) == 0

    out = capsys.readouterr().out
    assert f"Reading pages (2 cases): {folder / 'index.html'}" in out and "Nothing was written to MLflow" in out
    assert _pages(folder) == pages
    assert _mlflow_state(experiment, queued) == before
    assert not any(REPO_ROOT.resolve() in p.resolve().parents for p in folder.iterdir())


def test_the_write_guard_catches_a_rewrite_of_the_tags_and_of_the_question(
    experiment: str, store: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard above is real: rewriting identical tags, or the question's text, is caught."""
    from mlflow.genai.label_schemas import list_label_schemas

    run_id = _judged_run(experiment, long_first=False)
    labels.ensure_label_schemas({NAME: _rubric()}, experiment)
    (schema,) = [s for s in list_label_schemas(experiment) if s.name == f"judge.{NAME}"]
    with monkeypatch.context() as guarded:
        _no_writes_to_mlflow(guarded)
        with pytest.raises(AssertionError, match="MLflow was written to"):
            labels.write_review_views([run_id], {NAME: _rubric()})
        with pytest.raises(AssertionError, match="MLflow was written to"):
            labels.ensure_label_schemas({NAME: _rubric()}, experiment, {NAME: "Another wording."})
    assert [s.instruction for s in list_label_schemas(experiment) if s.name == f"judge.{NAME}"] == [schema.instruction]


def test_the_pages_never_follow_the_samples_order_which_rotates_over_the_verdicts(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from mlflow.genai.review_queues import list_review_queues

    from agentic_librarian.evals import cli
    from test.unit.test_evals_judging import MODEL

    run_id = _judged_run(experiment, ("yes", "yes", "no", "no", "cannot", "cannot"), long_first=False)
    sample = list(labels.plan_labelling([run_id], {NAME: _rubric()}, n=6, model=MODEL).chosen)
    monkeypatch.setattr(label_pages, "PAGES_DIR", tmp_path / "pages")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    rubrics_dir = _rubrics_dir(tmp_path)

    assert cli.main(["label", run_id, "--rubrics-dir", str(rubrics_dir), "--n", "6"]) == 0

    (queue,) = list_review_queues(experiment_id=experiment)
    folder = label_pages.queue_folder(queue.name, queue.queue_id, tmp_path / "pages")
    written = _pages(folder)
    order = _page_traces(folder)
    assert sorted(order) == sorted(sample) and len(order) == 6
    assert order == label_pages.page_order(sample)  # the trace ids alone decide it
    if sample != sorted(sample):
        assert order != sample
    for page in folder.iterdir():
        page.unlink()
    assert cli.main(["label", run_id, "--rubrics-dir", str(rubrics_dir), "--pages-only"]) == 0
    assert _pages(folder) == written  # what plain label wrote is what --pages-only writes for the queue
    capsys.readouterr()


def test_a_queued_trace_of_a_run_not_named_never_loses_its_page_silently(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from agentic_librarian.evals import cli

    run_a = _judged_run(experiment, ("no", "yes"), long_first=False)
    run_b = _judged_run(experiment, ("cannot", "no"), long_first=False)
    monkeypatch.setattr(label_pages, "PAGES_DIR", tmp_path / "pages")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    rubrics_dir = _rubrics_dir(tmp_path)
    assert cli.main(["label", run_a, run_b, "--rubrics-dir", str(rubrics_dir), "--n", "4"]) == 0
    capsys.readouterr()
    (folder,) = (tmp_path / "pages").iterdir()
    written = _pages(folder)
    assert len(written) == 5

    for command in (
        ["label", run_a, "--rubrics-dir", str(rubrics_dir), "--pages-only"],
        ["label", run_a, "--rubrics-dir", str(rubrics_dir), "--n", "4"],
    ):
        assert cli.main(command) == 1
        err = capsys.readouterr().err
        assert "2 queued traces would get no reading page" in err and run_b in err and run_a not in err
        assert "No page of this queue was written or removed" in err and "--pages-only" in err
        assert _pages(folder) == written


def test_pages_only_takes_no_flag_that_writes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentic_librarian.evals import cli

    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///unused.db")
    for flag in ("--refresh-view", "--install-view"):
        assert cli.main(["label", "--pages-only", flag, "r1"]) == 1
        assert "--pages-only writes the reading pages" in capsys.readouterr().err
