"""Ask a helper agent one question and get its structured answer, whichever provider runs it (GH #189, ADR-122).

A helper that needs no tools (the Analyst, later the Critic) is one model call: fixed instructions, a text,
and an answer in a format. That needs no agent framework, and code decides when it is made. So a provider
supplies ONE function, a `Run`: it sends a `HelperRequest` and returns a `HelperAnswer`. Gemini's is
`agents/gemini_helper.py`; another provider's is one more line in `_PROVIDERS`.

What a `Run` promises:

1. The instructions go first and unchanged. They are the same bytes for every reader, which is what lets a
   provider cache them; the text is what differs.
2. The provider is made to answer in the format, and the answer is read with `read_answer`.
3. Every answer it is billed for is a usage row (`core.usage.record_llm_call`), the unusable ones too.
4. An unusable answer is a `HelperAnswer` with a `problem`, never an exception and never half an answer.

`ask` never raises for anything a model or a network can do, and logs the kind of problem alone: the request
and the answer hold the reader's words.

It blocks. Call it from a worker thread, as tools run; the turn's context has to come along, or the usage row
has no reader.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from agentic_librarian.core.llm_json import json_payload

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# failed: no answer came (an error, a time limit). refused: the provider would not answer. cut_off: the answer
# hit the length limit. wrong_format: an answer came that is not what was asked for.
Problem = Literal["failed", "refused", "cut_off", "wrong_format"]


@dataclass(frozen=True)
class HelperRequest(Generic[T]):
    """One question to a helper.

    Attributes:
        helper: The helper's name, for the log.
        model: The provider's model id.
        instructions: What the helper is and how it answers: the same for every reader.
        text: This request: who the reader is and what they want. Out of `repr`, and it stays out of logs.
        answer: The format of the answer.
        timeout_seconds: How long one try may take. In the trial of 2026-12-28 the slowest answer of the small
            model took 2.3 seconds, and of any model 9.3.
        max_output_tokens: The most the answer may cost, thinking included.
    """

    helper: str
    model: str
    instructions: str = field(repr=False)
    text: str = field(repr=False)
    answer: type[T]
    timeout_seconds: float = 12.0
    max_output_tokens: int = 8192


@dataclass(frozen=True)
class HelperAnswer(Generic[T]):
    """What came of a question: the answer, or what went wrong.

    Attributes:
        data: The answer; None when there is a problem. Out of `repr`: it can hold the reader's words.
        problem: What went wrong; None when nothing did.
        detail: The problem in a word or two, safe to log.
    """

    data: T | None = field(default=None, repr=False)
    problem: Problem | None = None
    detail: str = ""


Run = Callable[[HelperRequest[Any]], HelperAnswer[Any]]

# Named, not imported, so that asking one provider never loads another's SDK.
_PROVIDERS: dict[str, tuple[str, str]] = {"gemini": ("agentic_librarian.agents.gemini_helper", "run")}


def provider_run(provider: str) -> Run:
    """The function a provider supplies.

    Raises:
        ValueError: If the provider is not registered.
    """
    try:
        module, function = _PROVIDERS[provider]
    except KeyError:
        raise ValueError(f"no helper calls for provider {provider!r} (known: {', '.join(_PROVIDERS)})") from None
    return getattr(importlib.import_module(module), function)


def ask(request: HelperRequest[T], *, provider: str = "gemini", run: Run | None = None) -> HelperAnswer[T]:
    """Ask a helper.

    Args:
        request: The question.
        provider: Who answers it: the provider of the conversation (`chat.backend.Route.provider`).
        run: A provider's function, in place of the registered one.

    Returns:
        The answer, or a problem to carry on without.

    Raises:
        ValueError: If the provider is not registered. That is a mistake in the code, not in a turn.
    """
    run = run or provider_run(provider)
    try:
        answer = run(request)
    except Exception as error:  # noqa: BLE001 - rule 4: nothing a provider does may end the reader's turn
        answer = HelperAnswer(problem="failed", detail=type(error).__name__)
    if answer.problem is not None:
        logger.warning("helper %s gave no usable answer: %s (%s)", request.helper, answer.problem, answer.detail)
    return answer


def read_answer(text: str | None, request: HelperRequest[T]) -> HelperAnswer[T]:
    """A model's text as the answer that was asked for, or `wrong_format`."""
    if not text or not text.strip():
        return HelperAnswer(problem="wrong_format", detail="empty")
    try:
        return HelperAnswer(data=request.answer.model_validate_json(json_payload(text)))
    except ValidationError as error:
        # The kinds alone: the message quotes the answer.
        kinds = sorted({found["type"] for found in error.errors(include_url=False, include_input=False)})
        return HelperAnswer(problem="wrong_format", detail=", ".join(kinds))
