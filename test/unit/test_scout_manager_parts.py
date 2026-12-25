"""GH #304: ScoutManager asks (`collect`) and merges (`merge`) in two steps, so the completion
pass can ask the catalog sources under each of a work's Author credits, choose one
(`supporting`), and ask the model scouts once. `enrich` is the two steps in a row."""

from __future__ import annotations

import pytest
import requests
from urllib3.exceptions import MaxRetryError

from agentic_librarian.scouts import errors
from agentic_librarian.scouts import metadata_scout as md_scout

TITLE = "Cinder"
AUTHOR = "Marissa Meyer"
PUBLISHER = "Perfection Learning Corporation"


class _Scout(md_scout.BaseScout):
    """Answers by the author asked under, and records every call."""

    def __init__(self, name: str, answers: dict, *, catalog: bool = True):
        super().__init__(api_key=None)
        self.source_name = name
        self.catalog_record = catalog
        self._answers = answers
        self.calls: list[tuple] = []

    def search(self, title: str, author: str, **kwargs) -> dict:
        self.calls.append((title, author, kwargs))
        answer = self._answers.get(author, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def _record(author: str | None = AUTHOR, title: str = TITLE, **more) -> dict:
    contributors = [{"name": author, "role": "Author"}] if author else []
    return {"title": title, "contributors": contributors, **more}


def _manager(*scouts: _Scout) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager


def _three() -> tuple[_Scout, _Scout, _Scout]:
    hardcover = _Scout("Hardcover", {AUTHOR: _record(isbn_13="9781427215000", publication_date="2012-01-01")})
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400), PUBLISHER: _record(PUBLISHER, page_count=390)})
    model = _Scout("Model", {AUTHOR: {"narrator_names": ["Rebecca Soler"], "audio_minutes": 606}}, catalog=False)
    return hardcover, google, model


@pytest.mark.parametrize(
    ("catalog", "asked"),
    [(True, ["Hardcover", "GoogleBooks"]), (False, ["Model"]), (None, ["Hardcover", "GoogleBooks", "Model"])],
    ids=["catalog_sources_only", "the_others_only", "every_scout"],
)
def test_collect_asks_the_scouts_it_is_told_to_with_the_callers_arguments(catalog, asked):
    scouts = _three()
    manager = _manager(*scouts)

    found = manager.collect(TITLE, AUTHOR, "audiobook", catalog=catalog, edition_only=True)

    assert [scout.source_name for scout, _answer in found] == asked
    assert [scout.source_name for scout in scouts if scout.calls] == asked
    for scout in scouts:
        assert scout.calls in ([], [(TITLE, AUTHOR, {"format": "audiobook", "edition_only": True})])


def test_collect_leaves_out_a_scout_that_failed_or_found_nothing(capsys):
    failing = _Scout("Failing", {AUTHOR: RuntimeError("429 boom")})
    empty = _Scout("Empty", {})
    good = _Scout("Good", {AUTHOR: _record(page_count=400)})

    found = _manager(failing, empty, good).collect(TITLE, AUTHOR)

    assert [(scout.source_name, answer) for scout, answer in found] == [("Good", _record(page_count=400))]
    assert "Failing scout failed" in capsys.readouterr().out


def test_answers_collected_apart_merge_to_what_enrich_returns_whatever_order_they_come_in():
    whole = _manager(*_three()).enrich(TITLE, AUTHOR, format="audiobook", edition_only=True)

    manager = _manager(*_three())
    catalog = manager.collect(TITLE, AUTHOR, "audiobook", catalog=True, edition_only=True)
    others = manager.collect(TITLE, AUTHOR, "audiobook", catalog=False, edition_only=True)
    merged = manager.merge([*others, *reversed(catalog)], title=TITLE, author=AUTHOR, format="audiobook")

    assert merged == whole
    assert merged["source_priority"] == ["Hardcover", "GoogleBooks", "Model"]
    assert (merged["isbn_13"], merged["page_count"], merged["audio_minutes"]) == ("9781427215000", 400, 606)
    assert "catalog_sources" not in merged  # the row carries no key of this change


def test_merging_nothing_gives_nothing():
    assert _manager(*_three()).merge([], title=TITLE, author=AUTHOR) == {}


def test_supporting_names_the_catalog_sources_whose_record_lists_the_credit_in_priority_order():
    manager = _manager(*_three())

    def support(author: str) -> list[tuple[int, str]]:
        return manager.supporting(manager.collect(TITLE, author, "audiobook"), title=TITLE, author=author)

    # The model's answer is merged, and is no evidence of a credit.
    assert support(AUTHOR) == [(0, "Hardcover"), (1, "GoogleBooks")]
    assert support(PUBLISHER) == [(1, "GoogleBooks")]
    assert support("Nobody At All") == []


def test_a_record_that_lists_no_contributors_stands_behind_no_credit():
    """Review of PR #318: the record guard accepts such a record under ANY author (there is
    nothing to compare), so it is merged, and it says nothing about who wrote the book."""
    nameless = _Scout("Nameless", {PUBLISHER: _record(None, page_count=390)})
    manager = _manager(nameless)
    found = manager.collect(TITLE, PUBLISHER)

    assert manager.merge(found, title=TITLE, author=PUBLISHER)["source_priority"] == ["Nameless"]
    assert manager.supporting(found, title=TITLE, author=PUBLISHER) == []


def test_a_refused_record_stands_behind_no_credit():
    another_book = _Scout("AnotherBook", {AUTHOR: _record(title="Scarlet")})
    another_author = _Scout("AnotherAuthor", {PUBLISHER: _record(AUTHOR)})
    manager = _manager(another_book, another_author)

    assert manager.supporting(manager.collect(TITLE, AUTHOR), title=TITLE, author=AUTHOR) == []
    assert manager.supporting(manager.collect(TITLE, PUBLISHER), title=TITLE, author=PUBLISHER) == []


def test_two_scouts_of_one_source_count_once_at_the_better_place():
    first = _Scout("Hardcover", {AUTHOR: _record()})
    between = _Scout("GoogleBooks", {AUTHOR: _record()})
    second = _Scout("Hardcover", {AUTHOR: _record()})
    manager = _manager(first, between, second)

    found = manager.collect(TITLE, AUTHOR)

    assert manager.supporting(found, title=TITLE, author=AUTHOR) == [(0, "Hardcover"), (1, "GoogleBooks")]


def test_a_model_answer_stands_behind_no_credit_even_when_it_names_the_author():
    # A model repeats the author it was asked under: that is no second source.
    model = _Scout("Model", {PUBLISHER: _record(PUBLISHER, narrator_names=["Rebecca Soler"])}, catalog=False)
    manager = _manager(model)
    found = manager.collect(TITLE, PUBLISHER, "audiobook")

    assert [scout.source_name for scout, _answer in found] == ["Model"]
    assert manager.supporting(found, title=TITLE, author=PUBLISHER) == []


# --- a source the caller cannot do without (GH #304, the 2026-12-25 sweep) -------------------------
#
# Hardcover answered 429 to nine requests of a 35-fill sweep. `collect` reported each as a
# failed scout and left it out, exactly as it leaves out a source with no record, and the
# fills were completed from the lower-priority sources alone.


def _unavailable(text: str = "Hardcover did not answer") -> errors.SourceUnavailableError:
    return errors.SourceUnavailableError(text)


def test_a_source_that_must_answer_and_did_not_ends_the_asking_before_any_other_scout_is_asked():
    hardcover = _Scout("Hardcover", {AUTHOR: _unavailable()})
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400)})
    model = _Scout("Model", {AUTHOR: {"narrator_names": ["Rebecca Soler"]}}, catalog=False)
    manager = _manager(hardcover, google, model)

    with pytest.raises(errors.RequiredSourceUnavailableError) as raised:
        manager.collect(TITLE, AUTHOR, "audiobook", must_answer=("Hardcover",), edition_only=True)

    assert raised.value.source_name == "Hardcover"
    assert isinstance(raised.value.__cause__, errors.SourceUnavailableError)
    # The caller's keyword is the manager's own: no scout is handed it.
    assert hardcover.calls == [(TITLE, AUTHOR, {"format": "audiobook", "edition_only": True})]
    assert (google.calls, model.calls) == ([], [])


def test_enrich_passes_on_the_sources_that_must_answer():
    hardcover = _Scout("Hardcover", {AUTHOR: _unavailable()})
    model = _Scout("Model", {AUTHOR: {"narrator_names": ["Rebecca Soler"]}}, catalog=False)

    with pytest.raises(errors.RequiredSourceUnavailableError):
        _manager(hardcover, model).enrich(TITLE, AUTHOR, format="audiobook", must_answer=("Hardcover",))

    assert model.calls == []


def test_a_required_source_is_not_a_source_unavailable_error():
    """Handlers of `SourceUnavailableError` read an unavailable source as one that said
    nothing; this error must never be caught by one of them."""
    assert not issubclass(errors.RequiredSourceUnavailableError, errors.SourceUnavailableError)


@pytest.mark.parametrize(
    "must_answer",
    [pytest.param((), id="nothing_named"), pytest.param(("GoogleBooks",), id="another_source_named")],
)
def test_without_being_named_an_unavailable_source_is_left_out_as_before(capsys, must_answer):
    hardcover = _Scout("Hardcover", {AUTHOR: _unavailable()})
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400)})

    found = _manager(hardcover, google).collect(TITLE, AUTHOR, must_answer=must_answer)

    assert [(scout.source_name, answer) for scout, answer in found] == [("GoogleBooks", _record(page_count=400))]
    assert "Hardcover scout failed" in capsys.readouterr().out


def test_a_named_source_that_answers_or_has_no_record_changes_nothing():
    hardcover, google, model = _three()
    plain = _manager(*_three()).collect(TITLE, AUTHOR, "audiobook")

    found = _manager(hardcover, google, model).collect(TITLE, AUTHOR, "audiobook", must_answer=("Hardcover",))
    nothing = _manager(_Scout("Hardcover", {})).collect(TITLE, AUTHOR, must_answer=("Hardcover",))

    assert [(scout.source_name, answer) for scout, answer in found] == [
        (scout.source_name, answer) for scout, answer in plain
    ]
    assert nothing == []  # no record is an answer


def test_a_named_source_that_crashed_is_not_read_as_an_outage(capsys):
    """Only "did not answer" ends the asking. A scout that broke on an answer it got is
    reported and left out, as it always was: asking again would break again."""
    hardcover = _Scout("Hardcover", {AUTHOR: KeyError("document")})
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400)})

    found = _manager(hardcover, google).collect(TITLE, AUTHOR, must_answer=("Hardcover",))

    assert [scout.source_name for scout, _answer in found] == ["GoogleBooks"]
    assert "Hardcover scout failed" in capsys.readouterr().out


class _Answer:
    """A `requests` response, as far as `APIScout._make_request` reads one."""

    def __init__(self, status: int, body: object):
        self.status_code = status
        self._body = body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)

    def json(self) -> object:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _hardcover(monkeypatch, outcome: object) -> tuple[md_scout.HardcoverScout, list]:
    """The real Hardcover scout with its HTTP session replaced: every request gets `outcome`
    (raised when it is an exception)."""
    scout = md_scout.HardcoverScout(api_key="k")
    sent: list[tuple] = []

    def _request(method, url, **kwargs):
        sent.append((method, url))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(scout._session, "request", _request)
    return scout, sent


# What `requests` raises once the session's `Retry` has used its tries on 429 answers: the
# text is the one in the 2026-12-25 log lines.
RATE_LIMITED = requests.exceptions.RetryError(
    "HTTPSConnectionPool(host='api.hardcover.app', port=443): Max retries exceeded with url: /v1/graphql "
    "(Caused by ResponseError('too many 429 error responses'))"
)


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(RATE_LIMITED, id="rate_limited_429"),
        pytest.param(requests.exceptions.ReadTimeout("read timed out"), id="timeout"),
        pytest.param(requests.exceptions.ConnectionError("connection refused"), id="refused"),
        pytest.param(_Answer(401, {"error": "invalid token"}), id="expired_key_401"),
        pytest.param(_Answer(200, requests.exceptions.JSONDecodeError("no json", "", 0)), id="body_not_json"),
        pytest.param(_Answer(200, {"message": "upstream"}), id="neither_data_nor_errors"),
    ],
)
def test_a_hardcover_that_did_not_answer_is_an_outage_whatever_the_cause(monkeypatch, capsys, outcome):
    """The real scout, down to its HTTP session: the request layer answers {} for all of
    these, and `_graphql` raises for {}. One request is sent and nothing else is asked."""
    scout, sent = _hardcover(monkeypatch, outcome)
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400)})
    manager = _manager(scout, google)

    with pytest.raises(errors.RequiredSourceUnavailableError) as raised:
        manager.collect(TITLE, AUTHOR, "ebook", must_answer=("HardcoverScout",), edition_only=True)

    assert raised.value.source_name == "HardcoverScout"
    assert sent == [("POST", "https://api.hardcover.app/v1/graphql")]
    assert google.calls == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"data": {"search": {"results": {"hits": []}}}}, id="no_hit"),
        pytest.param({"errors": [{"message": "field not found"}]}, id="query_refused"),
    ],
)
def test_a_hardcover_that_answered_without_the_book_is_no_outage(monkeypatch, body):
    scout, sent = _hardcover(monkeypatch, _Answer(200, body))
    google = _Scout("GoogleBooks", {AUTHOR: _record(page_count=400)})

    found = _manager(scout, google).collect(TITLE, AUTHOR, "ebook", must_answer=("HardcoverScout",))

    assert [source.source_name for source, _answer in found] == ["GoogleBooks"]
    assert len(sent) == 1


def test_the_search_retry_makes_four_tries_and_does_not_wait_as_long_as_the_server_asks():
    """The arithmetic in two_phase.py and edition_fill_sweep.py stands on these: a request is
    sent at most four times, waits 0 + 2 + 4 s between tries (urllib3 2.x: no wait before
    the first retry), and ignores Retry-After."""
    retry = md_scout._API_RETRY

    assert (retry.total, retry.backoff_factor, retry.respect_retry_after_header) == (3, 1.0, False)
    assert 429 in retry.status_forcelist
    waits = []
    for _try in range(3):
        retry = retry.increment(method="POST", url="/v1/graphql", response=_Refusal())
        waits.append(retry.get_backoff_time())
    assert waits == [0, 2.0, 4.0]
    with pytest.raises(MaxRetryError):
        retry.increment(method="POST", url="/v1/graphql", response=_Refusal())


class _Refusal:
    """A 429 answer, as far as `Retry.increment` reads one."""

    status = 429
    headers: dict = {}

    def get_redirect_location(self) -> bool:
        return False
