"""A fake Claude API at the HTTP wire, for driving the real chat mesh on ADK's `AnthropicLlm` (GH #190, slice 2).

The fake sits inside a REAL `anthropic.AsyncAnthropic`: its `http_client` is an `httpx2.AsyncClient` on a
`MockTransport` whose handler answers from per-agent scripts. So everything above the socket runs for real: ADK's
request building and response parsing, and the SDK's serialisation, headers, status-to-exception mapping and retries.
That is lower than replacing `client.messages.create`, and it is what the key and environment checks need (the
headers a request actually carries, where it actually goes, the exceptions the SDK actually raises). What it does not
run is the SDK's real network transport.

No request leaves the process; the key is an obviously fake string.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx2
import pytest

# Recognisable and plainly not a key: the leak checks search every output for it.
FAKE_KEY = "sk-ant-api03-OFFLINE-PROOF-NOT-A-KEY-7f3c9e1d"
BASE_URL = "https://api.anthropic.com"

# Model ids per mesh agent for these tests; read by `services.model_for` and `core.tiers.grounding_model_name`.
LIBRARIAN_MODEL = "claude-sonnet-5-5"
SPECIALIST_MODEL = "claude-haiku-5-5"
EXPLORER_MODEL = "claude-sonnet-5-5"
MODEL_SETTINGS = {
    "LIBRARIAN_MODEL": LIBRARIAN_MODEL,
    "ANALYST_MODEL": SPECIALIST_MODEL,
    "CRITIC_MODEL": SPECIALIST_MODEL,
    "GROUNDING_MODEL": EXPLORER_MODEL,
}

_AGENT_NAME = re.compile(r'Your internal name is "([^"]+)"')


@dataclass(frozen=True)
class Http:
    """A scripted HTTP answer that is not a message: an error status, its JSON body and headers."""

    status: int
    body: dict
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Sent:
    """One HTTP request as it left the SDK."""

    agent: str
    method: str
    url: str
    headers: dict[str, str]
    body: dict


def system_text(body: dict) -> str:
    """The request's system prompt as one string (ADK sends a str; a cached prompt is a list of blocks)."""
    system = body.get("system", "")
    if isinstance(system, list):
        return "".join(block.get("text", "") for block in system)
    return system


HELPER_EXPLORER = "Explorer helper"


def agent_of(body: dict) -> str:
    """The mesh agent a request is from, read off the identity line ADK puts in every agent's system prompt.

    A helper call (`claude_helper`, slice 3) is no ADK agent and has no identity line; one that offers the web search
    is the Claude Explorer's, scripted under `HELPER_EXPLORER`."""
    match = _AGENT_NAME.search(system_text(body))
    if match:
        return match.group(1)
    if any(tool.get("name") == "web_search" for tool in body.get("tools") or []):
        return HELPER_EXPLORER
    return "?"


def usage(
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read: int | None = None,
    cache_write: int | None = None,
) -> dict:
    """A Messages API `usage` object."""
    counts: dict[str, Any] = {"input_tokens": input_tokens, "output_tokens": output_tokens}
    if cache_read is not None:
        counts["cache_read_input_tokens"] = cache_read
    if cache_write is not None:
        counts["cache_creation_input_tokens"] = cache_write
    return counts


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def thinking_block(thinking: str, signature: str) -> dict:
    return {"type": "thinking", "thinking": thinking, "signature": signature}


def tool_use_block(tool_id: str, name: str, tool_input: dict) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}


def message(*blocks: dict, usage: dict, stop_reason: str | None = None) -> dict:
    """A scripted Claude reply. The model and id are filled in when it is served; the stop reason defaults to
    `tool_use` when a block asks for a tool, else `end_turn`."""
    if stop_reason is None:
        stop_reason = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    return {"content": list(blocks), "usage": usage, "stop_reason": stop_reason}


def error(status: int, kind: str, text: str, headers: dict[str, str] | None = None) -> Http:
    """A scripted API error in the shape the Messages API sends."""
    return Http(status, {"type": "error", "error": {"type": kind, "message": text}}, headers or {})


class ClaudeWire:
    """The fake Claude API: answers each request from the calling agent's script and keeps every request.

    A script entry is a `message(...)` dict or an `Http` error. An agent with no entry left gets an error 500,
    which the test sees as a failure, never as a silent answer.
    """

    def __init__(self) -> None:
        self.scripts: dict[str, list[dict | Http]] = {}
        self.sent: list[Sent] = []
        self._served = 0

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        agent = agent_of(body)
        self.sent.append(Sent(agent, request.method, str(request.url), dict(request.headers), body))
        script = self.scripts.get(agent)
        if not script:
            return httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "unscripted"}})
        entry = script.pop(0)
        if isinstance(entry, Http):
            return httpx2.Response(entry.status, json=entry.body, headers=entry.headers)
        self._served += 1
        served = {
            "id": f"msg_offline_{self._served:03d}",
            "type": "message",
            "role": "assistant",
            "model": body.get("model"),
            "stop_sequence": None,
            **entry,
        }
        return httpx2.Response(200, json=served, headers={"request-id": f"req_offline_{self._served:03d}"})

    def bodies(self, agent: str) -> list[dict]:
        """The JSON bodies `agent` sent, in order."""
        return [s.body for s in self.sent if s.agent == agent]

    def leftovers(self) -> dict[str, int]:
        return {agent: len(entries) for agent, entries in self.scripts.items() if entries}


def scrub_anthropic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every `ANTHROPIC_*` setting, so nothing in a developer's or CI's environment reaches the client."""
    for name in list(os.environ):
        if name.upper().startswith("ANTHROPIC"):
            monkeypatch.delenv(name)


def claude_client(wire: ClaudeWire, *, max_retries: int = 0, open_telemetry: Any = False, **extra: Any) -> Any:
    """A real `AsyncAnthropic` on the fake wire, built the way issues.md (#190) requires: an explicit credential,
    base address and headers, and OpenTelemetry decided explicitly."""
    import anthropic

    return anthropic.AsyncAnthropic(
        api_key=FAKE_KEY,
        base_url=BASE_URL,
        default_headers={},
        open_telemetry=open_telemetry,
        max_retries=max_retries,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(wire.handle)),
        **extra,
    )


def seat_claude(monkeypatch: pytest.MonkeyPatch, client: Any) -> None:
    """Build every mesh agent on ADK's `AnthropicLlm` around `client`, through the same patch point the scripted
    Gemini tests use (`services._gemini`), with the Claude model ids set as the agents' model settings."""
    from google.adk.models.anthropic_llm import AnthropicLlm

    from agentic_librarian.agents import services

    for name, value in MODEL_SETTINGS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(services, "_gemini", lambda name: AnthropicLlm(model=name, client=client))
