import httpx
import pytest

from agentic_librarian import llm_retry
from agentic_librarian.llm_retry import RETRY_OPTIONS, genai_http_options
from test.genai_fakes import captured, error_body, route


def test_retry_options_cover_transient_codes():
    for code in (429, 500, 502, 503, 504):
        assert code in RETRY_OPTIONS.http_status_codes
    assert RETRY_OPTIONS.attempts >= 3


def test_genai_http_options_carries_retry():
    ho = genai_http_options()
    assert ho.retry_options is RETRY_OPTIONS


def test_genai_http_options_sets_timeout():
    """#103: every Gemini call must carry a client-side timeout. HttpOptions.timeout is
    MILLISECONDS (google-genai 2.8.0) — 120s accommodates grounded deep-scout calls."""
    from agentic_librarian.llm_retry import GENAI_TIMEOUT_MS, genai_http_options

    assert GENAI_TIMEOUT_MS == 120_000
    assert genai_http_options().timeout == 120_000


# --- the Interactions transport: our own bounded retry around the SDK call (GH #193 Task 2b) ----------
# The SDK's own Interactions retry makes attempts+1 tries and sleeps whatever Retry-After the
# server sends, uncapped; it is switched off and `call_with_retries` applies RETRY_OPTIONS.


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """Every wait, ours and (if any slipped through) the SDK's; none really sleeps."""
    from google.genai._gaos.utils import retries as sdk_retries

    waited: list[float] = []
    monkeypatch.setattr(llm_retry, "_sleep", waited.append)
    monkeypatch.setattr(sdk_retries.time, "sleep", lambda s: waited.append(("sdk", s)))
    return waited


def _real_create(handler):
    from google import genai

    client = genai.Client(api_key="test-key", http_options=llm_retry.genai_http_options())
    bodies = route(client, handler)
    resource = llm_retry.without_sdk_retries(client.interactions)

    def call():
        # Referencing the client keeps it alive: a collected genai.Client closes its transport.
        assert client is not None
        return resource.create(model="m", input="p", store=False, automatic_continuation=False)

    return call, bodies


def test_a_constant_503_makes_exactly_the_configured_number_of_tries(sleeps):
    from google.genai import _interactions

    call, bodies = _real_create(lambda r: httpx.Response(503, json=error_body(503, "overloaded")))

    with pytest.raises(_interactions.InternalServerError):
        llm_retry.call_with_retries(call)

    assert len(bodies) == RETRY_OPTIONS.attempts == 5
    assert len(sleeps) == RETRY_OPTIONS.attempts - 1
    assert all(isinstance(s, float) for s in sleeps), "the SDK must not retry or sleep on its own"


def test_a_long_retry_after_never_makes_a_wait_longer_than_the_max_delay(sleeps):
    def handler(request):
        if handler.n < 3:
            handler.n += 1
            return httpx.Response(429, headers={"retry-after": "120"}, json=error_body(429, "slow down"))
        return httpx.Response(200, json=captured())

    handler.n = 0
    call, bodies = _real_create(handler)

    interaction = llm_retry.call_with_retries(call)

    assert interaction.status == "completed"
    assert len(bodies) == 4
    assert len(sleeps) == 3
    assert all(isinstance(s, float) and 0 < s <= RETRY_OPTIONS.max_delay for s in sleeps)


def test_connection_failures_and_timeouts_are_retried_then_raised(sleeps):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    call, bodies = _real_create(handler)
    with pytest.raises(Exception, match="(?i)timed out"):
        llm_retry.call_with_retries(call)
    assert len(bodies) == RETRY_OPTIONS.attempts


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_other_client_errors_are_not_retried(sleeps, status):
    call, bodies = _real_create(lambda r: httpx.Response(status, json=error_body(status, "no")))
    from google.genai import _interactions

    with pytest.raises(_interactions.APIStatusError) as caught:
        llm_retry.call_with_retries(call)
    assert caught.value.status_code == status
    assert len(bodies) == 1
    assert sleeps == []


def test_the_backoff_is_exponential_with_jitter_and_capped():
    delays = [llm_retry.backoff_delay(n, jitter=0.0) for n in range(8)]
    assert delays[:5] == [1.0, 2.0, 4.0, 8.0, 16.0]
    assert max(delays) == RETRY_OPTIONS.max_delay
    assert all(llm_retry.backoff_delay(n, jitter=1.0) <= RETRY_OPTIONS.max_delay for n in range(8))
    assert llm_retry.backoff_delay(0, jitter=1.0) == 1.0 + 1.0
