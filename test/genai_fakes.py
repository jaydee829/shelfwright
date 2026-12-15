"""Drive the REAL google-genai Interactions client offline: an ``httpx.MockTransport`` replaces the
network under ``client.interactions.create``, so request serialisation, response parsing, error
classes and retry behaviour are the SDK's own (GH #193).

``CAPTURED_SCHEMA_SEARCH`` is the 2026-12-15 capture of a schema + google_search call
(``ix_schema_search_massif.json``), with its opaque signatures and the search-suggestion HTML
shortened; every field the code reads is as captured."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable

import httpx

CAPTURED_SCHEMA_SEARCH: dict = {
    "status": "completed",
    "usage": {
        "total_tokens": 116,
        "total_input_tokens": 77,
        "input_tokens_by_modality": [{"modality": "text", "tokens": 77}],
        "total_cached_tokens": 0,
        "total_output_tokens": 39,
        "total_tool_use_tokens": 0,
        "total_thought_tokens": 0,
        "grounding_tool_count": [{"type": "google_search", "count": 2}],
        "initial_input_tokens": 77,
    },
    "created": "2026-12-15T11:49:27Z",
    "updated": "2026-12-15T11:49:27Z",
    "service_tier": "standard",
    "steps": [
        {
            "id": "call_11610305112650770121",
            "signature": "Et4CCtsCCAIS1gIB",
            "type": "google_search_call",
            "arguments": {"queries": ["Massif Garth Nix audiobook narrators duration", "Massif Garth Nix audible"]},
            "search_type": "web_search",
        },
        {
            "call_id": "call_11610305112650770121",
            "signature": "Eur6AQrm",
            "type": "google_search_result",
            "result": [{"search_suggestions": "<style>.container{}</style>"}],
        },
        {"signature": "EqMBCqAB", "type": "thought"},
        {
            "content": [
                {
                    "text": '{\n  "title": "Massif",\n  "narrators": [\n    "Ray Porter"\n  ],\n  "audio_minutes": 657\n}',
                    "type": "text",
                }
            ],
            "type": "model_output",
        },
    ],
    "object": "interaction",
    "model": "gemini-3.5-flash-lite",
}


def captured(**changes) -> dict:
    """A deep copy of the capture with top-level fields replaced."""
    return {**copy.deepcopy(CAPTURED_SCHEMA_SEARCH), **changes}


def error_body(status: int, message: str) -> dict:
    return {"error": {"code": status, "message": message, "status": "ERROR"}}


def route(client, handler: Callable[[httpx.Request], httpx.Response]) -> list[dict]:
    """Send every request ``client`` makes to ``handler``; returns the JSON bodies it receives."""
    bodies: list[dict] = []

    def record(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content) if request.content else {})
        return handler(request)

    client._api_client._httpx_client._transport = httpx.MockTransport(record)
    return bodies


def interactions_error(status: int, message: str = "provider said no") -> Exception:
    """The exception the real ``client.interactions.create`` raises for an HTTP ``status``."""
    from google import genai

    from agentic_librarian.llm_retry import genai_http_options, without_sdk_retries

    client = genai.Client(api_key="test-key", http_options=genai_http_options())
    route(client, lambda _request: httpx.Response(status, json=error_body(status, message)))
    try:
        without_sdk_retries(client.interactions).create(model="m", input="p", store=False, automatic_continuation=False)
    except Exception as error:  # noqa: BLE001 - the error is the product
        return error
    raise AssertionError(f"HTTP {status} did not raise")


def generate_content_error(status: int, message: str = "provider said no") -> Exception:
    """The exception google-genai's generateContent path raises for an HTTP ``status``."""
    from google.genai import errors

    cls = errors.ClientError if status < 500 else errors.ServerError
    return cls(status, error_body(status, message))
