"""Ask a helper agent one question and get its structured answer, whichever provider runs it (GH #189, ADR-122).

A helper that needs none of our tools (the Analyst, the Explorer that looks for books for an idea, later the
Critic) is one model call: fixed instructions, a text, and an answer in a format. That needs no agent framework,
and code decides when it is made. So a provider supplies ONE function, a `Run`: it sends a `HelperRequest` and
returns a `HelperAnswer`. Gemini's is `agents/gemini_helper.py`, Claude's `agents/claude_helper.py` (eval only);
another provider's is one more line in `_PROVIDERS`. The web is the provider's own search, switched on by the request
(`HelperRequest.web_search`): each provider searches in its own way, and no tool of ours is involved.

What a `Run` promises:

1. The instructions go first and unchanged. They are the same bytes for every reader, which is what lets a
   provider cache them; the text is what differs.
2. The provider is made to answer in the format, and the answer is read with `read_answer`.
3. Every answer it is billed for is a usage row (`core.usage.record_llm_call`), the unusable ones too.
4. An unusable answer is a `HelperAnswer` with a `problem`, never an exception and never half an answer.
5. It ends by itself soon after the request's time limit, and starts no second try once the turn is over
   (`turn_context.is_turn_over`). It runs in a thread of its own, which nobody can stop.
6. With `web_search` it offers the model the provider's web search, and logs what was searched as the other
   web calls do (`core.search_log.log_grounded_search`).
7. With `read_url` it offers the model the provider's own page reader and nothing else, and gives data back only
   when the provider reports that it read exactly that address; otherwise the answer is `unreadable`, however many
   books its text lists, since a failed read can come back as a list the model remembered (GH #56, ADR-137). A
   provider without a page reader answers `unreadable` without sending anything. Our server never opens the page.

`ask` never raises, and logs the kind of problem alone: the request and the answer hold the reader's words. It
answers within the time limit whatever the provider does: a limit inside a client library may be one for each read,
which an answer that trickles in never reaches. An answer that comes later is thrown away, and metered (3). It
also stops waiting when the reader's turn is over.

It blocks. Call it from a worker thread, as tools run; the turn's context has to come along, or the usage row
has no reader.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, Literal, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from agentic_librarian.core import background
from agentic_librarian.core.ideas_models import THINKING_LEVELS
from agentic_librarian.core.links import address_refusal
from agentic_librarian.core.llm_json import decode_stray_escapes_in, json_payload

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# failed: no answer came (an error, a time limit). refused: the provider would not answer. cut_off: the answer
# hit the length limit. wrong_format: an answer came that is not what was asked for. unreadable: the page of a
# `read_url` request was not read, or not that page (rule 7).
Problem = Literal["failed", "refused", "cut_off", "wrong_format", "unreadable"]


@dataclass(frozen=True)
class HelperRequest(Generic[T]):
    """One question to a helper.

    Attributes:
        helper: The helper's name, for the log.
        model: The provider's model id.
        instructions: What the helper is and how it answers: the same for every reader.
        text: This request: who the reader is and what they want. Out of `repr`, and it stays out of logs.
        answer: The format of the answer.
        timeout_seconds: How long the whole call may take, every try included. In the trial of 2026-12-28 the
            slowest answer of the small model took 2.3 seconds, and of any model 9.3.
        max_output_tokens: The most the answer may cost, thinking included.
        web_search: Whether the model may search the web, with the provider's own search. What the pages say is
            data: the instructions of such a helper have to say so.
        read_url: An address for the provider's own page reader to read (rule 7), from `ideas.page.read_page`,
            which checks the reader pasted it. Construction refuses any address `core.links.address_refusal` refuses,
            whoever builds the request. It must appear in `text`, where the provider's reader looks for it. Never with
            `web_search`: a search beside the reader could fill a page it did not read from elsewhere. Out of `repr`:
            the address may be private to the reader.
        max_searches: With `web_search`, the most searches this request may run, where the provider's search takes
            such a limit (Claude's `max_uses`); None leaves the provider's own. Gemini's grounding takes none.
        thinking_level: Gemini's thinking level for this call, one of `core.ideas_models.THINKING_LEVELS`; None sends
            none, and the model thinks at its own default. Only the Critic's step and the web request for each idea
            set it, from their settings (ADR-153). Claude's helper refuses a request that carries one.
    """

    helper: str
    model: str
    instructions: str = field(repr=False)
    text: str = field(repr=False)
    answer: type[T]
    timeout_seconds: float = 12.0
    max_output_tokens: int = 8192
    web_search: bool = False
    read_url: str | None = field(default=None, repr=False)
    max_searches: int | None = None
    thinking_level: str | None = None

    def __post_init__(self) -> None:
        if self.thinking_level is not None and self.thinking_level not in THINKING_LEVELS:
            raise ValueError(f"the thinking level must be one of {', '.join(THINKING_LEVELS)}, or None")
        if self.read_url is None:
            return
        if self.web_search:
            raise ValueError("the page reader never rides with web search")
        if self.read_url not in self.text:
            raise ValueError("the address to read must be in the request's text")
        refusal = address_refusal(self.read_url)
        if refusal is not None:
            # Whoever built this request, an address the link check refuses never reaches a provider's page reader.
            raise ValueError(f"the address to read is refused by the link check ({refusal})")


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


# What a run handed to `ask` explicitly (the Claude Explorer's, GH #190) is wrapped in: itself, except while the eval
# notes every question asked (`evals.helper_calls`, which wraps the registered providers through `_registered`).
def observe_explicit(run: Run) -> Run:
    """The run as it is; the eval replaces this function while it notes questions."""
    return run


# Named, not imported, so that asking one provider never loads another's SDK.
# Claude's (eval only, GH #190) answers with the turn's own client, which the Claude chat backend puts in the turn's
# context (`claude_helper.serving`); with none there it answers `failed` and sends nothing.
_PROVIDERS: dict[str, tuple[str, str]] = {
    "gemini": ("agentic_librarian.agents.gemini_helper", "run"),
    "claude": ("agentic_librarian.agents.claude_helper", "run"),
}


def ask(request: HelperRequest[T], *, provider: str = "gemini", run: Run | None = None) -> HelperAnswer[T]:
    """Ask a helper. Never raises, and takes no longer than the request allows.

    Args:
        request: The question.
        provider: Who answers it: the provider of the conversation (`chat.backend.Route.provider`).
        run: A provider's function, in place of the registered one.

    Returns:
        The answer, or a problem to carry on without: also when the provider has no helper calls yet.
    """
    if run is None and provider not in _PROVIDERS:
        answer: HelperAnswer[T] = HelperAnswer(problem="failed", detail=f"no helper calls for provider {provider!r}")
    else:
        try:
            answer = _in_time(observe_explicit(run) if run is not None else _registered(provider), request)
        except Exception as error:  # noqa: BLE001 - rule 4: nothing a provider does may end the reader's turn
            answer = HelperAnswer(problem="failed", detail=type(error).__name__)
    if answer.problem is not None:
        logger.warning("helper %s gave no usable answer: %s (%s)", request.helper, answer.problem, answer.detail)
    return answer


def _registered(provider: str) -> Run:
    module, function = _PROVIDERS[provider]
    return getattr(importlib.import_module(module), function)


def _in_time(run: Run, request: HelperRequest[T]) -> HelperAnswer[T]:
    """What ``run`` answers, or TimeoutError when the time or the turn is over. It runs in the caller's context."""
    time_left = background.TimeLeft(request.timeout_seconds)
    if time_left.is_up():  # the turn is over, or an earlier part took all the time: nothing is sent
        raise TimeoutError
    came = background.start(lambda: run(request), f"helper-{request.helper}")
    if not time_left.wait(came):
        raise TimeoutError
    return came.result()


def read_answer(text: str | None, request: HelperRequest[T]) -> HelperAnswer[T]:
    """A model's text as the answer that was asked for, or `wrong_format`."""
    if not text or not text.strip():
        return HelperAnswer(problem="wrong_format", detail="empty")
    try:
        data = request.answer.model_validate_json(json_payload(text))
    except ValidationError as error:
        # The kinds alone: the message quotes the answer.
        kinds = sorted({found["type"] for found in error.errors(include_url=False, include_input=False)})
        return HelperAnswer(problem="wrong_format", detail=", ".join(kinds))
    # Every text field: a name a model escaped twice ("Dj\u00e8l") would otherwise reach the
    # look-up as the six characters and be refused by the sources (eval 2026-12-28).
    return HelperAnswer(data=decode_stray_escapes_in(data))


_DEFAULT_PORTS = {"http": 80, "https": 443}


def same_address(reported: str | None, asked: str) -> bool:
    """Whether a provider's record of an address it read names the address that was asked for (rule 7).

    A fetcher may write the scheme and host in lower case, the default port out or in, and a bare host with its
    slash; a fragment never reaches the site. Anything else (another path, a query dropped or changed, another
    host) is another page.
    """
    if not reported:
        return False
    try:
        one, two = urlsplit(reported.strip()), urlsplit(asked.strip())
        ports = (
            (one.port or _DEFAULT_PORTS.get(one.scheme.lower())),
            (two.port or _DEFAULT_PORTS.get(two.scheme.lower())),
        )
    except ValueError:
        return False
    return (
        one.scheme.lower() == two.scheme.lower()
        and _ascii_host(one.hostname) == _ascii_host(two.hostname)
        and ports[0] == ports[1]
        and (one.path or "/") == (two.path or "/")
        and one.query == two.query
        and one.username is None
        and one.password is None
    )


def _ascii_host(host: str | None) -> str | None:
    """A host as DNS sees it: punycode, lower case, no trailing dot. None when it has no such form."""
    try:
        return (host or "").rstrip(".").encode("idna").decode("ascii").lower() or None
    except UnicodeError:
        return None
