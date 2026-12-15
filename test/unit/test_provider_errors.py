"""A provider failure is an outage whichever google-genai API raised it (GH #193 Task 2b).

generateContent raises ``google.genai.errors.APIError`` with the HTTP status in ``code``; the
Interactions API raises the ``google.genai._interactions`` classes with it in ``status_code``.
The Interactions errors here are raised by the real SDK client over a mock transport."""

from __future__ import annotations

from uuid import uuid4

import pytest

from agentic_librarian.core.provider_errors import mentions_account_problem, status_code_of
from agentic_librarian.style_vocab.outage import is_provider_outage
from test.genai_fakes import generate_content_error, interactions_error

RAISERS = {"generate_content": generate_content_error, "interactions": interactions_error}


@pytest.fixture(params=sorted(RAISERS))
def raise_as(request):
    return RAISERS[request.param]


@pytest.mark.parametrize("status", [429, 500, 503, 401, 403])
def test_a_rate_limit_server_error_or_rejected_key_is_an_outage_on_both_transports(raise_as, status):
    error = raise_as(status)
    assert status_code_of(error) == status
    assert is_provider_outage(error) is True


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("API key not valid. Please pass a valid API key.", True),
        ("The billing account for the project is disabled", True),
        ("Invalid JSON payload: unknown field 'schema'", False),
    ],
)
def test_a_400_is_an_outage_only_when_it_is_about_the_key_or_account(raise_as, message, expected):
    error = raise_as(400, message)
    assert status_code_of(error) == 400
    assert mentions_account_problem(error) is expected
    assert is_provider_outage(error) is expected


@pytest.mark.parametrize("status", [404, 422])
def test_other_client_errors_are_about_the_request(raise_as, status):
    assert is_provider_outage(raise_as(status)) is False


def test_interactions_timeouts_and_connection_failures_are_outages():
    import httpx
    from google import genai

    from agentic_librarian.llm_retry import genai_http_options, without_sdk_retries
    from test.genai_fakes import route

    for failure in (httpx.ReadTimeout("slow"), httpx.ConnectError("refused")):

        def fail(request, failure=failure):
            failure.request = request
            raise failure

        client = genai.Client(api_key="test-key", http_options=genai_http_options())
        route(client, fail)
        with pytest.raises(Exception) as caught:
            without_sdk_retries(client.interactions).create(model="m", input="p", store=False)
        assert is_provider_outage(caught.value) is True, type(caught.value).__name__


def test_an_interrupted_continuation_is_an_outage():
    """Scouts turn continuation off, so this should not be raised; if it is, the provider
    stopped mid-answer, which says nothing about the subject."""
    from google.genai import errors

    error = errors.ContinuationInterruptedError("hop failed", continuation_token="t")
    assert is_provider_outage(error) is True


@pytest.mark.parametrize(("status", "transient"), [(429, True), (500, True), (503, True), (401, False), (403, False)])
def test_the_rescout_stops_on_an_interactions_outage_and_says_whether_it_may_pass(monkeypatch, status, transient):
    """The re-scout pauses and retries a transient outage but stops at once on a rejected key;
    no failure record is written for either (the subject was not scouted)."""
    from agentic_librarian.etl import style_rescout as sr
    from agentic_librarian.style_vocab import service
    from agentic_librarian.style_vocab.pipeline import Subject
    from test.style_fakes import FakeScout
    from test.unit.test_style_rescout import NOW, _CountingManager

    monkeypatch.setattr(
        sr, "load_subject", lambda session, entity, entity_id: Subject(entity, entity_id, title="Book", authors=("A",))
    )
    monkeypatch.setattr(sr, "_attempted_since", lambda *a: False)
    failures: list = []
    monkeypatch.setattr(service, "record_scout_failure", lambda session, *a, **k: failures.append(a) or True)

    outcome = sr.scout_entity(
        _CountingManager(),
        FakeScout({"Book": interactions_error(status)}),
        sr.PlannedEntity("works", str(uuid4()), "never_scouted"),
        since=NOW,
    )

    assert outcome.status == sr.OUTAGE
    assert outcome.transient is transient
    assert failures == []
