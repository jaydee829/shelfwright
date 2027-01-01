"""HTTP contract of the request-access routes (GH #165) with the persistence layer faked.
What executes for real here: auth mapping, name validation, token verification, the HTML
pages and their headers, and the mail path (against a recording SMTP fake). The SQL runs
for real in test/integration/test_access_request_flow.py."""

import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.access import mailer, service, tokens
from agentic_librarian.api import auth as auth_module
from agentic_librarian.api.main import app
from test.access_fakes import (
    SIGNING_SECRET,
    FakeSMTP,
    clear_access_env,
    configure_access_env,
    decision_links,
)

client = TestClient(app)
AUTH = {"Authorization": "Bearer good"}
CLAIMS = {"uid": "uid-ada", "email": "Ada@Example.com", "email_verified": True}
DECISION = "/api/access-request/decision"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    configure_access_env(monkeypatch)
    FakeSMTP.reset()
    monkeypatch.setattr(mailer, "_smtp_factory", FakeSMTP)
    monkeypatch.setattr(auth_module, "_verify_token", lambda token: dict(CLAIMS))


class FakeStore:
    """In-memory stand-in for access.service that records every call."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.status = service.StatusView("none")
        self.submit_result = service.SubmitResult(service.PENDING, None)
        self.unnotified_job: service.NoticeJob | None = None
        self.request: service.RequestView | None = None
        self.decide_result: service.DecisionResult | None = None
        self.unavailable = False

    def _guard(self):
        if self.unavailable:
            raise service.AccessRequestsUnavailableError("missing")

    def get_status(self, db, identity):
        self.calls.append(("get_status", identity))
        self._guard()
        return self.status

    def submit(self, db, identity, first_name, last_name, *, notify):
        self.calls.append(("submit", identity, first_name, last_name, notify))
        self._guard()
        return self.submit_result

    def claim_unnotified(self, db, identity):
        self.calls.append(("claim_unnotified", identity))
        self._guard()
        return self.unnotified_job

    def release_notice(self, db, notice):
        self.calls.append(("release_notice", notice.request_id))

    def get_request(self, db, request_id):
        self.calls.append(("get_request", request_id))
        self._guard()
        return self.request

    def decide(self, db, request_id, action, *, via):
        self.calls.append(("decide", request_id, action, via))
        self._guard()
        return self.decide_result

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture()
def store(monkeypatch):
    fake = FakeStore()
    for name in ("get_status", "submit", "claim_unnotified", "release_notice", "get_request", "decide"):
        monkeypatch.setattr(service, name, getattr(fake, name))
    return fake


def _request(status=service.PENDING, **overrides) -> service.RequestView:
    fields = {
        "id": uuid4(),
        "email": "ada@example.com",
        "first_name": "Ada",
        "last_name": "Lovelace",
        "status": status,
        "created_at": datetime(2026, 12, 1, tzinfo=UTC),
        "decided_at": None if status == service.PENDING else datetime(2026, 12, 2, tzinfo=UTC),
        "last_notified_at": None,
    }
    fields.update(overrides)
    return service.RequestView(**fields)


def _token(request_id, action="approve", **kwargs) -> str:
    return tokens.sign(request_id, action, secret=SIGNING_SECRET, **kwargs)


# --- requester routes: identity ------------------------------------------------------


@pytest.mark.parametrize(("method", "kwargs"), [("get", {}), ("post", {"json": {"first_name": "A", "last_name": "B"}})])
def test_requester_routes_need_a_bearer_token(store, method, kwargs):
    assert getattr(client, method)("/api/access-request", **kwargs).status_code == 401
    assert store.calls == []


@pytest.mark.parametrize(
    "claims",
    [
        {"uid": "u", "email": "ada@example.com", "email_verified": False},
        {"uid": "u", "email": "ada@example.com"},
        {"uid": "u", "email": "ada@example.com", "email_verified": "true"},  # only literal True counts
        {"uid": "u", "email_verified": True},
        {"uid": "", "email": "ada@example.com", "email_verified": True},
        {"uid": "u", "email": "ada@example.com\r\nBcc: x@evil.example", "email_verified": True},
        {"uid": "u", "email": "a@example.com, b@evil.example", "email_verified": True},
    ],
)
def test_unverified_or_unsafe_identity_is_refused_before_anything_is_stored(store, monkeypatch, claims):
    monkeypatch.setattr(auth_module, "_verify_token", lambda token: claims)
    assert client.get("/api/access-request", headers=AUTH).status_code == 403
    r = client.post("/api/access-request", headers=AUTH, json={"first_name": "Ada", "last_name": "L"})
    assert r.status_code == 403
    assert store.calls == []
    assert FakeSMTP.outbox() == []


def test_invalid_firebase_token_is_401(store, monkeypatch):
    def _raise(token):
        raise ValueError("bad")

    monkeypatch.setattr(auth_module, "_verify_token", _raise)
    assert client.get("/api/access-request", headers=AUTH).status_code == 401
    assert store.calls == []


def test_status_is_keyed_only_on_the_callers_own_verified_identity(store):
    """No enumeration: there is no parameter that could select another person's request."""
    store.status = service.StatusView(service.PENDING)
    r = client.get("/api/access-request?email=victim@example.com&id=123", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"status": "pending"}  # status only: no names, no dates
    assert store.calls == [("get_status", service.Identity(uid="uid-ada", email="ada@example.com"))]


def test_submit_uses_the_token_email_and_ignores_any_email_in_the_body(store):
    r = client.post(
        "/api/access-request",
        headers=AUTH,
        json={"first_name": "  Ada ", "last_name": "Lovelace", "email": "victim@example.com", "status": "approved"},
    )
    assert r.status_code == 200
    assert r.json() == {"status": "pending"}
    assert store.calls == [
        ("submit", service.Identity(uid="uid-ada", email="ada@example.com"), "Ada", "Lovelace", True)
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"first_name": "", "last_name": "Lovelace"},
        {"first_name": "Ada", "last_name": "   "},
        {"first_name": "Ada\r\nBcc: x@evil.example", "last_name": "L"},
        {"first_name": "<img src=x onerror=alert(1)>", "last_name": "L"},
        {"first_name": "Ada", "last_name": "evil.example"},
        {"first_name": "A" * 51, "last_name": "L"},
        {"first_name": "Ada"},
        {"first_name": 7, "last_name": "L"},
    ],
)
def test_bad_names_are_422_and_nothing_is_stored_or_sent(store, body):
    r = client.post("/api/access-request", headers=AUTH, json=body)
    assert r.status_code == 422
    assert store.calls == []
    assert FakeSMTP.outbox() == []


def test_already_a_member_is_told_approved_and_no_names_echo(store):
    store.submit_result = service.SubmitResult(service.APPROVED, None)
    r = client.post("/api/access-request", headers=AUTH, json={"first_name": "Ada", "last_name": "L"})
    assert r.json() == {"status": "approved"}
    assert FakeSMTP.outbox() == []


# --- requester routes: notification ---------------------------------------------------


def _submit_with_notice(store, **notice_overrides):
    rid = uuid4()
    fields = {"request_id": rid, "email": "ada@example.com", "first_name": "Ada", "last_name": "Lovelace"}
    fields.update(notice_overrides)
    store.submit_result = service.SubmitResult(
        service.PENDING, service.NoticeJob(other_pending=3, claimed_at=datetime(2026, 12, 1, tzinfo=UTC), **fields)
    )
    r = client.post("/api/access-request", headers=AUTH, json={"first_name": "Ada", "last_name": "Lovelace"})
    return rid, r


def test_submit_emails_the_operator_signed_links_for_exactly_this_request(store):
    rid, r = _submit_with_notice(store)
    assert r.status_code == 200
    ((msg, from_addr, to_addrs),) = FakeSMTP.outbox()
    assert to_addrs == ["operator@example.com"]  # the operator, and nobody else
    assert from_addr == "access@shelfwright.app"
    links = decision_links(msg)
    for action in ("approve", "decline"):
        url = links[action]
        assert url.startswith("https://shelfwright.app/api/access-request/decision?t=")
        decision = tokens.verify(url.split("?t=", 1)[1], secret=SIGNING_SECRET)
        assert decision.request_id == rid
        assert decision.action == action
    # The requester never sees a token: the links exist only in the operator's mailbox.
    assert "t=" not in r.text and "v1." not in r.text


def test_links_use_configured_base_url_never_the_request_host(store):
    """Host-header injection must not be able to point the Approve link at another server."""
    rid = uuid4()
    store.submit_result = service.SubmitResult(
        service.PENDING,
        service.NoticeJob(rid, "ada@example.com", "Ada", "Lovelace", 0, datetime(2026, 12, 1, tzinfo=UTC)),
    )
    r = client.post(
        "/api/access-request",
        headers={**AUTH, "Host": "evil.example", "X-Forwarded-Host": "evil.example"},
        json={"first_name": "Ada", "last_name": "Lovelace"},
    )
    assert r.status_code == 200
    ((msg, _from, _to),) = FakeSMTP.outbox()
    assert "evil.example" not in msg.as_string()


@pytest.mark.parametrize("failure", [TimeoutError("hung"), OSError("down")])
def test_mail_failure_does_not_fail_or_lose_the_submission(store, failure):
    FakeSMTP.fail_with = failure
    _rid, r = _submit_with_notice(store)
    assert r.status_code == 200
    assert r.json()["status"] == "pending"
    # A notice that definitely did not go out hands its slot back, so it can be retried
    # and does not count toward the daily cap.
    assert store.calls == [store.calls[0], ("release_notice", _rid)]
    assert store.calls[0][0] == "submit"


def test_a_failed_send_pauses_mail_so_failures_cannot_be_looped(store):
    """Releasing the slot on failure is only safe because mail then pauses: otherwise one
    account could re-submit in a loop and turn a mail outage into an SMTP-attempt storm."""
    FakeSMTP.fail_with = OSError("down")
    _submit_with_notice(store)
    attempts = len(FakeSMTP.instances)
    assert attempts == 1 and not mailer.available()
    for _ in range(5):
        _submit_with_notice(store)
        client.get("/api/access-request", headers=AUTH)
    assert len(FakeSMTP.instances) == attempts  # not one more connection
    assert [c[-1] for c in store.calls if c[0] == "submit"][1:] == [False] * 5  # notify=False → no slot claimed


def test_a_send_still_in_flight_keeps_its_slot(store, monkeypatch):
    """UNKNOWN is not NOT_SENT: the message may yet arrive, so the slot is not released
    (a release here would re-notify on every page load while SMTP is merely slow)."""
    monkeypatch.setattr(mailer, "send_outcome", lambda cfg, msg: mailer.UNKNOWN)
    _rid, r = _submit_with_notice(store)
    assert r.status_code == 200
    assert store.names() == ["submit"]


def test_status_check_notifies_for_a_request_the_operator_never_heard_about(store):
    """The pending page has no form, so the status poll is the only thing that can rescue
    a request stored while mail was off, capped, or failing."""
    rid = uuid4()
    store.status = service.StatusView(service.PENDING, unnotified=True)
    store.unnotified_job = service.NoticeJob(
        rid, "ada@example.com", "Ada", "Lovelace", 0, datetime(2026, 12, 1, tzinfo=UTC)
    )
    r = client.get("/api/access-request", headers=AUTH)
    assert r.json() == {"status": "pending"}
    assert store.names() == ["get_status", "claim_unnotified"]
    ((msg, _from, to_addrs),) = FakeSMTP.outbox()
    assert to_addrs == ["operator@example.com"]
    assert tokens.verify(decision_links(msg)["approve"].split("?t=", 1)[1], secret=SIGNING_SECRET).request_id == rid


def test_status_check_for_an_already_notified_or_decided_request_sends_nothing(store):
    store.status = service.StatusView(service.PENDING, unnotified=False)
    for _ in range(3):
        assert client.get("/api/access-request", headers=AUTH).json() == {"status": "pending"}
    assert store.names() == ["get_status"] * 3
    assert FakeSMTP.instances == []


@pytest.mark.parametrize(("mail", "signing"), [(False, True), (True, False)])
def test_status_check_claims_nothing_while_mail_is_unconfigured(store, monkeypatch, mail, signing):
    configure_access_env(monkeypatch, mail=mail, signing=signing)
    store.status = service.StatusView(service.PENDING, unnotified=True)
    assert client.get("/api/access-request", headers=AUTH).json() == {"status": "pending"}
    assert store.names() == ["get_status"]


@pytest.mark.parametrize(("mail", "signing"), [(False, True), (True, False), (False, False)])
def test_unconfigured_mail_or_signing_stores_without_claiming_a_notice(store, monkeypatch, mail, signing):
    configure_access_env(monkeypatch, mail=mail, signing=signing)
    r = client.post("/api/access-request", headers=AUTH, json={"first_name": "Ada", "last_name": "Lovelace"})
    assert r.status_code == 200
    assert store.calls[0][0] == "submit" and store.calls[0][-1] is False  # notify=False
    assert FakeSMTP.instances == []


def test_weak_signing_secret_counts_as_unconfigured(store, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_SIGNING_SECRET", "tooshort")
    client.post("/api/access-request", headers=AUTH, json={"first_name": "Ada", "last_name": "Lovelace"})
    assert store.calls[0][-1] is False
    assert FakeSMTP.instances == []


@pytest.mark.parametrize("method", ["get", "post"])
def test_missing_table_is_503_not_500(store, method):
    store.unavailable = True
    kwargs = {"json": {"first_name": "Ada", "last_name": "Lovelace"}} if method == "post" else {}
    r = getattr(client, method)("/api/access-request", headers=AUTH, **kwargs)
    assert r.status_code == 503
    assert FakeSMTP.outbox() == []


# --- decision page: GET never mutates --------------------------------------------------


def _assert_hardened(r):
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-frame-options"] == "DENY"
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "form-action 'self'" in csp
    assert "script" not in csp and "unsafe-inline" not in csp
    assert "<script" not in r.text.lower()


@pytest.mark.parametrize("action", ["approve", "decline"])
def test_get_renders_a_confirm_form_and_never_decides(store, action):
    store.request = _request()
    token = _token(store.request.id, action)
    for _ in range(3):  # a mail scanner may fetch the link repeatedly
        r = client.get(DECISION, params={"t": token})
    assert r.status_code == 200
    _assert_hardened(r)
    assert store.names() == ["get_request"] * 3  # read-only: decide was never called
    assert FakeSMTP.instances == []
    assert f'<form method="post" action="{DECISION}">' in r.text
    assert f'name="t" value="{token}"' in r.text
    assert "Ada Lovelace" in r.text and "ada@example.com" in r.text
    assert ("Approve access" in r.text) == (action == "approve")
    assert ("Decline request" in r.text) == (action == "decline")


def test_page_escapes_stored_values(store):
    """Second line of defence: even a row that somehow bypassed validation renders inert."""
    store.request = _request(first_name="<script>alert(1)</script>", last_name='"><img src=x>', email="a&b@example.com")
    r = client.get(DECISION, params={"t": _token(store.request.id)})
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "<img" not in r.text
    assert "a&amp;b@example.com" in r.text


@pytest.mark.parametrize("status", [service.APPROVED, service.DECLINED])
@pytest.mark.parametrize("action", ["approve", "decline"])
def test_get_for_a_decided_request_shows_the_outcome_and_offers_no_form(store, status, action):
    store.request = _request(status=status)
    r = client.get(DECISION, params={"t": _token(store.request.id, action)})
    assert r.status_code == 200
    assert "<form" not in r.text
    assert f"already <strong>{status}</strong>" in r.text
    assert "decide" not in store.names()


def _assert_names_nobody(r) -> None:
    # The page's style tag carries a random nonce. Searched with it in, "Ada" was found inside a nonce once
    # ("...ZAdaw...") and stopped a deploy; the nonce is taken out before the request's fields are looked for.
    shown = re.sub(r'nonce="[^"]*"', "", r.text)
    assert 'nonce="' in r.text and "nonce" not in shown
    for field in ("Ada", "Lovelace", "ada@example.com"):
        assert field not in shown


def test_the_nonce_is_left_out_when_a_page_is_searched_for_the_request():
    class _Page:
        text = '<style nonce="PxtfIqWhmZAdawWWmmJ52Q">p{}</style><h1>This link has expired</h1>'

    _assert_names_nobody(_Page())

    class _Leaks:
        text = '<style nonce="abc">p{}</style><p>Ada Lovelace</p>'

    with pytest.raises(AssertionError):
        _assert_names_nobody(_Leaks())


def test_tampered_token_reveals_nothing_about_the_request(store):
    store.request = _request()
    token = _token(store.request.id, "decline").replace(".decline.", ".approve.")
    for r in (client.get(DECISION, params={"t": token}), client.post(DECISION, data={"t": token})):
        assert r.status_code == 400
        _assert_hardened(r)
        _assert_names_nobody(r)
    assert store.calls == []  # not even a lookup


def test_expired_token_is_410_and_reveals_nothing(store):
    store.request = _request()
    token = _token(store.request.id, now=1_000_000_000)
    for r in (client.get(DECISION, params={"t": token}), client.post(DECISION, data={"t": token})):
        assert r.status_code == 410
        assert "expired" in r.text
        _assert_names_nobody(r)
    assert store.calls == []


@pytest.mark.parametrize("secret", [None, "", "tooshort"])
def test_missing_signing_secret_fails_closed_for_get_and_post(store, monkeypatch, secret):
    store.request = _request()
    token = _token(store.request.id)
    if secret is None:
        monkeypatch.delenv("ACCESS_REQUEST_SIGNING_SECRET")
    else:
        monkeypatch.setenv("ACCESS_REQUEST_SIGNING_SECRET", secret)
    assert client.get(DECISION, params={"t": token}).status_code == 503
    assert client.post(DECISION, data={"t": token}).status_code == 503
    assert store.calls == []


def test_no_token_at_all_is_400(store):
    assert client.get(DECISION).status_code == 400
    assert client.post(DECISION).status_code == 400
    assert store.calls == []


def test_unknown_request_is_404(store):
    store.request = None
    assert client.get(DECISION, params={"t": _token(uuid4())}).status_code == 404


def test_decision_pages_degrade_when_the_table_is_missing(store):
    store.unavailable = True
    token = _token(uuid4())
    assert client.get(DECISION, params={"t": token}).status_code == 503
    assert client.post(DECISION, data={"t": token}).status_code == 503


def test_decision_pages_need_no_firebase_session(store, monkeypatch):
    """The operator taps the link on a phone with no session: no Authorization header, and
    Firebase verification must not even be attempted."""

    def _boom(token):
        raise AssertionError("decision pages must not touch Firebase")

    monkeypatch.setattr(auth_module, "_verify_token", _boom)
    store.request = _request()
    store.decide_result = service.DecisionResult(service.DECLINED, _request(status=service.DECLINED))
    token = _token(store.request.id, "decline")
    assert client.get(DECISION, params={"t": token}).status_code == 200
    assert client.post(DECISION, data={"t": token}).status_code == 200


def test_logs_never_contain_a_token(store, caplog):
    import logging

    store.request = _request()
    good = _token(store.request.id)
    bad = good[:-4] + "AAAA"
    with caplog.at_level(logging.DEBUG):
        client.get(DECISION, params={"t": good})
        client.get(DECISION, params={"t": bad})
        client.post(DECISION, data={"t": bad})
    # OUR loggers only: the httpx test client logs the URLs it requests, which says nothing
    # about the app. (Platform request logs do record the link's query string in prod —
    # that residual is named in ADR-065.)
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("agentic_librarian"))
    assert "decision link rejected" in ours  # the rejection IS logged, by fingerprint
    signature_good, signature_bad = good.rsplit(".", 1)[1], bad.rsplit(".", 1)[1]
    assert signature_good not in ours and signature_bad not in ours
    assert SIGNING_SECRET not in ours


# --- decision POST ---------------------------------------------------------------------


def test_post_performs_the_tokens_own_action_on_the_tokens_own_request(store):
    """The CSRF/parameter-swap case: every other input is ignored, so a genuine token can
    only ever do the one thing it was signed for."""
    decline_target, other = uuid4(), uuid4()
    store.decide_result = service.DecisionResult(service.DECLINED, _request(status=service.DECLINED))
    token = _token(decline_target, "decline")
    r = client.post(
        f"{DECISION}?action=approve&id={other}&request_id={other}",
        data={"t": token, "action": "approve", "id": str(other), "request_id": str(other)},
    )
    assert r.status_code == 200
    assert store.calls == [("decide", decline_target, "decline", "link")]
    assert FakeSMTP.outbox() == []  # declines are silent


def test_post_ignores_a_token_in_the_query_string(store):
    """Only the form body counts — otherwise a crafted link could act on a plain GET-like
    navigation, and the token would be logged twice."""
    token = _token(uuid4())
    r = client.post(f"{DECISION}?t={token}")
    assert r.status_code == 400
    assert store.calls == []


@pytest.mark.parametrize(
    "body",
    [
        b"t=" + b"A" * 4000,
        b"x=" + b"A" * 4000,
        b"\xff\xfe",
        b"t=a&t=b",
        b"&".join(b"k%d=v" % i for i in range(50)),
    ],
)
def test_hostile_form_bodies_are_rejected_without_work(store, body):
    r = client.post(DECISION, content=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 400
    assert store.calls == []


def test_approve_emails_only_the_requester_and_reports_it(store):
    approved = _request(status=service.APPROVED)
    store.decide_result = service.DecisionResult(service.APPROVED, approved)
    r = client.post(DECISION, data={"t": _token(approved.id)})
    assert r.status_code == 200
    _assert_hardened(r)
    assert "Account created" in r.text and "emailed them" in r.text
    ((msg, _from, to_addrs),) = FakeSMTP.outbox()
    assert to_addrs == ["ada@example.com"]
    assert msg["To"] == "ada@example.com" and msg["Bcc"] is None and msg["Cc"] is None
    assert "v1." not in msg.as_string()  # the requester's mail never carries a token


def test_approve_still_succeeds_when_the_requester_email_fails(store):
    FakeSMTP.fail_with = OSError("down")
    approved = _request(status=service.APPROVED)
    store.decide_result = service.DecisionResult(service.APPROVED, approved)
    r = client.post(DECISION, data={"t": _token(approved.id)})
    assert r.status_code == 200
    assert "Account created" in r.text and "may not have been sent" in r.text


@pytest.mark.parametrize("outcome", ["already_approved", "already_declined"])
def test_replay_after_a_decision_changes_nothing_and_sends_nothing(store, outcome):
    status = outcome.removeprefix("already_")
    decided = _request(status=status)
    store.decide_result = service.DecisionResult(outcome, decided)
    r = client.post(DECISION, data={"t": _token(decided.id, "approve")})
    assert r.status_code == 200
    assert f"already <strong>{status}</strong>" in r.text
    assert "<form" not in r.text
    assert FakeSMTP.outbox() == []


def test_conflict_is_409_and_sends_nothing(store):
    pending = _request()
    store.decide_result = service.DecisionResult("conflict", pending)
    r = client.post(DECISION, data={"t": _token(pending.id)})
    assert r.status_code == 409
    assert "still pending" in r.text
    assert FakeSMTP.outbox() == []


def test_post_for_a_vanished_request_is_404(store):
    store.decide_result = service.DecisionResult("not_found")
    assert client.post(DECISION, data={"t": _token(uuid4())}).status_code == 404


def test_confirm_page_token_round_trips_through_the_form(store):
    """What the operator's browser will actually submit is the hidden field's value."""
    store.request = _request()
    store.decide_result = service.DecisionResult(service.DECLINED, _request(status=service.DECLINED))
    page = client.get(DECISION, params={"t": _token(store.request.id, "decline")}).text
    hidden = re.search(r'name="t" value="([^"]+)"', page).group(1)
    client.post(DECISION, data={"t": hidden})
    assert store.calls[-1] == ("decide", store.request.id, "decline", "link")


def test_env_is_isolated_between_tests(monkeypatch):
    clear_access_env(monkeypatch)
    assert mailer.load_mail_config() is None
