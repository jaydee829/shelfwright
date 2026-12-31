"""Run tags, the readable case preview and the MLflow links: pure functions, no server."""

from __future__ import annotations

import pytest

from agentic_librarian.chat.thread_note import NOTE_FOOTER, NOTE_HEADER
from agentic_librarian.evals import review
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig
from agentic_librarian.evals.records import CaseRecord, Pick, ReaderState, StepRecord

_EMPTY = ReaderState(*(frozenset(),) * 6)


def _config() -> EvalConfig:
    return EvalConfig(
        name="critic-verdict",
        models={"librarian": "lib-m", "analyst": "ana-m", "critic": "cri-m", "explorer": "exp-m"},
        repeats=3,
        max_usd=5.0,
        settings={"WEB_FALLBACK_MODE": "off", "CHAT_CRITIC_VERDICT": "on"},
    )


def _pick(position: int, title: str, authors: tuple[str, ...], reason: str | None) -> Pick:
    return Pick("p", "w", title, position, "pitched", reason, (), None, None, None, (), authors=authors)


def _step(index: int, text: str, reply: str | None, picks: tuple[Pick, ...] = ()) -> StepRecord:
    return StepRecord(
        index=index,
        kind="message",
        turn_id="t",
        text=text,
        reply=reply,
        tool_calls=(),
        model_calls=(),
        picks=picks,
        refusals=(),
        state_before=_EMPTY,
        state_after=_EMPTY,
        seconds=1.0,
        error=None,
        applicable=True,
    )


def _case(steps: int = 2) -> Case:
    return Case.model_validate(
        {
            "id": "c",
            "reader": "cosy",
            "steps": [{"say": f"s{i}", "expect": {"move": "recommend"}} for i in range(steps)],
        }
    )


def test_run_tags_and_description() -> None:
    tags = review.run_tags(_config(), "critic-trial", "candidate", "a" * 64, "0123456789abcdef")

    assert tags == {
        "eval.config": "critic-verdict",
        "eval.comparison": "critic-trial",
        "eval.role": "candidate",
        "eval.case_set": "a" * 12,
        "eval.git": "0123456789",
    }
    assert "eval.comparison" not in review.run_tags(_config(), None, "base", "b" * 64, "unknown")
    description = review.run_description(_config(), 2)
    assert "\n" not in description
    assert description == (
        "critic-verdict, repeat 2 of 3: librarian lib-m, analyst ana-m, critic cri-m, explorer exp-m;"
        " settings CHAT_CRITIC_VERDICT=on, WEB_FALLBACK_MODE=off"
    )


def test_case_preview_reads_as_a_conversation_in_markdown() -> None:
    """Blank lines between the speakers and between steps: the review pane renders the preview as
    Markdown, where a single newline is no line break."""
    picks = (
        _pick(0, "Dune", ("Frank Herbert",), "Desert politics, like the book you loved."),
        _pick(1, "Anonymous Work", (), None),
    )
    leaky = f"{NOTE_HEADER}\nsecret note body\n{NOTE_FOOTER}\n\nHere you go."
    record = CaseRecord(
        "c",
        "cosy",
        (_step(1, "Something epic please", leaky, picks), _step(2, "Thanks", "You are welcome. APP NOTE echo")),
    )

    preview = review.case_preview(record, _case())

    assert preview == (
        "**Reader:** Something epic please\n"
        "\n"
        "**Librarian:** Here you go.\n"
        "\n"
        "1. **Dune** by Frank Herbert: Desert politics, like the book you loved.\n"
        "2. **Anonymous Work**\n"
        "\n"
        "---\n"
        "\n"
        "**Reader:** Thanks\n"
        "\n"
        "**Librarian:** (no reply)"
    )


def test_a_multi_line_reply_is_one_paragraph_in_the_preview() -> None:
    record = CaseRecord("c", "cosy", (_step(1, "hi\nthere", "line one\nline two\n\n- a list item"),))

    preview = review.case_preview(record, _case(1))

    assert preview == "**Reader:** hi there\n\n**Librarian:** line one line two - a list item"


def test_the_app_note_never_appears_in_a_preview() -> None:
    reply = f"before\n{NOTE_HEADER}\nsecret\n{NOTE_FOOTER}\nafter, then APP NOTE slips out\nlast"
    record = CaseRecord("c", "cosy", (_step(1, "hi", reply),))

    preview = review.case_preview(record, _case(1))
    conversation = review.case_conversation(record, _case(1))

    for text in (preview, conversation):
        assert "secret" not in text and "APP NOTE" not in text and NOTE_HEADER not in text
        assert "before" in text and "last" in text


def test_a_long_conversation_is_shortened_field_by_field_so_every_step_still_shows() -> None:
    picks = tuple(_pick(i, f"Book {i}", ("An Author",), "r" * 400) for i in range(3))
    record = CaseRecord("c", "cosy", tuple(_step(i, f"ask {i} " + "q" * 600, "x" * 3000, picks) for i in range(1, 4)))
    limit = review.response_preview_limit()

    preview = review.case_preview(record, _case(3))

    assert len(preview) <= limit
    assert preview.count("**Reader:** ask") == 3 and preview.count("**Librarian:**") == 3
    assert "…" in preview


def test_a_preview_that_cannot_fit_even_shortened_is_cut_with_a_closing_ellipsis() -> None:
    record = CaseRecord("c", "cosy", tuple(_step(i, "hi", "x" * 200) for i in range(1, 60)))
    limit = review.response_preview_limit()

    preview = review.case_preview(record, _case(59))
    conversation = review.case_conversation(record, _case(59))

    assert len(preview) == limit and preview.endswith("…")
    assert len(conversation) == review.conversation_tag_limit() and conversation.endswith("…")
    short = CaseRecord("c", "cosy", (_step(1, "hi", "short"),))
    assert review.case_conversation(short, _case(1)) == "Reader: hi\nLibrarian: short"


def test_the_request_preview_names_the_case_and_the_readers_first_message() -> None:
    record = CaseRecord("c", "cosy", (_step(1, "Something epic please", "ok"),))

    request = review.case_request_preview(record, _case(2))

    assert request == "**Case** c · **reader** cosy · 2 steps\n\n**Reader:** s0"
    long_case = Case.model_validate(
        {"id": "c", "reader": "cosy", "steps": [{"say": "w " * 2000, "expect": {"move": "recommend"}}]}
    )
    cut = review.case_request_preview(record, long_case)
    assert len(cut) <= review.request_preview_limit() and cut.endswith("…")


def test_a_button_press_reads_as_what_the_reader_did() -> None:
    case = Case.model_validate(
        {
            "id": "c",
            "reader": "cosy",
            "steps": [{"say": "Recommend one", "expect": {"move": "recommend"}}, {"press": "save", "pick": 1}],
        }
    )
    press = StepRecord(
        2, "press", "t", "press save on pick 1 of step 1", None, (), (), (), (), _EMPTY, _EMPTY, 1.0, None, True
    )
    record = CaseRecord("c", "cosy", (_step(1, "Recommend one", "Here", (_pick(0, "Dune", (), None),)), press))

    preview = review.case_preview(record, case)

    assert preview.endswith('---\n\n**Reader:** _(pressed "Save" on book 1 of step 1)_')


def test_the_limits_are_the_ones_the_installed_mlflow_enforces() -> None:
    """Read from MLflow's own column definitions and constant, so an MLflow change fails here."""
    from mlflow.store.tracking.dbmodels.models import SqlTraceInfo, SqlTraceTag
    from mlflow.tracing.constant import TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS

    assert review.response_preview_limit() == SqlTraceInfo.response_preview.type.length
    assert review.response_preview_limit() <= TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS
    assert review.request_preview_limit() == SqlTraceInfo.request_preview.type.length
    assert review.request_preview_limit() <= TRACE_REQUEST_RESPONSE_PREVIEW_MAX_LENGTH_OSS
    # The column stores more than MLflow serves back: the served limit is the one that counts (GH #418).
    assert review.conversation_tag_limit() < SqlTraceTag.value.type.length


def test_a_tag_value_at_the_limit_comes_back_whole_from_the_server_and_one_longer_does_not() -> None:
    """The cut GH #418 found: every trace the REST server serves passes ``TraceInfo.to_proto``, which cuts its tags.

    The earlier test compared the limit with the column only, and the sqlite store the other tests use never serves a
    trace through ``to_proto``, so nothing saw the 4,096-character cut.
    """
    from mlflow.entities import TraceInfo, TraceLocation, TraceState

    limit = review.conversation_tag_limit()
    whole, longer = "x" * limit, "y" * (limit + 1)
    info = TraceInfo(
        trace_id="tr-1",
        trace_location=TraceLocation.from_experiment_id("0"),
        request_time=0,
        state=TraceState.OK,
        tags={"whole": whole, "longer": longer},
    )

    served = TraceInfo.from_proto(info.to_proto()).tags

    assert served["whole"] == whole
    assert len(served["longer"]) == limit


def test_steps_that_did_not_run_are_counted_not_invented() -> None:
    record = CaseRecord("c", "cosy", (_step(1, "hi", None),))

    preview = review.case_preview(record, _case(3))

    assert preview.endswith("_(2 later steps not run)_")
    assert review.case_conversation(record, _case(3)).endswith("(2 later steps not run)")


def test_links_only_for_http_servers() -> None:
    run = review.run_link("http://localhost:5000", "7", "abc")
    assert run is not None and run.startswith("http://localhost:5000/#/experiments/7/runs/abc")
    assert review.run_link("http://localhost:5000/", "7", "abc") == run
    trace = review.trace_link("https://mlflow.example", "7", "tr-1")
    assert trace is not None and trace.startswith("https://mlflow.example/#/experiments/7/") and "tr-1" in trace
    assert review.run_link("sqlite:///x.db", "7", "abc") is None
    assert review.trace_link("sqlite:///x.db", "7", "tr-1") is None
    assert review.run_link("file:///tmp/mlruns", "7", "abc") is None


def test_queue_link_opens_the_review_queue_tab_with_the_queue_selected() -> None:
    link = review.queue_link("http://localhost:5000/", "7", "rq-1")

    assert link == "http://localhost:5000/#/experiments/7/review-queue?selectedQueueId=rq-1"
    assert review.queue_link("sqlite:///x.db", "7", "rq-1") is None


@pytest.mark.parametrize("comparison", ["ok-name_1", "a"])
def test_comparison_names_that_are_plain_are_accepted(comparison: str) -> None:
    assert review.check_comparison(comparison) == comparison


@pytest.mark.parametrize("comparison", ["", "Has Space", "UPPER", "a/b", "é"])
def test_comparison_names_that_are_not_plain_are_refused(comparison: str) -> None:
    from agentic_librarian.evals.errors import EvalInputError

    with pytest.raises(EvalInputError, match="comparison"):
        review.check_comparison(comparison)
