"""Request-access sign-up against real Postgres (GH #165, ADR-065).

Driven the way people will actually use it: a stranger's browser calls the JSON routes
with a Firebase token, the operator opens the links found in the captured email, and the
CLI is run through `main([...])`. Only Firebase verification and the SMTP socket are
faked. Every test asserts the full set of side effects: request row, users row, and
exactly which emails went to whom."""

import threading
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from agentic_librarian import cli
from agentic_librarian.access import mailer, service
from agentic_librarian.api import auth as auth_module
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import transcript
from agentic_librarian.db.models import AccessRequest, User
from agentic_librarian.db.session import DatabaseManager
from test.access_fakes import FakeSMTP, configure_access_env, decision_links

pytestmark = pytest.mark.db_integration

ADA = {"uid": "uid-ada", "email": "Ada@Example.com", "email_verified": True}
BOB = {"uid": "uid-bob", "email": "bob@example.com", "email_verified": True}
NAMES = {"first_name": "Ada", "last_name": "Lovelace"}
PROBE = "/api/conversations/current"


class CountingManager(DatabaseManager):
    """Measures the ADR-059 rule directly: how many sessions are open right now."""

    def __init__(self, url):
        super().__init__(url)
        self.open_sessions = 0
        self._lock = threading.Lock()

    def get_session(self):
        outer = super().get_session()
        manager = self

        class _Ctx:
            def __enter__(self):
                with manager._lock:
                    manager.open_sessions += 1
                return outer.__enter__()

            def __exit__(self, *exc):
                try:
                    return outer.__exit__(*exc)
                finally:
                    with manager._lock:
                        manager.open_sessions -= 1

        return _Ctx()


@pytest.fixture()
def db(db_url, monkeypatch):
    manager = CountingManager(db_url)
    monkeypatch.setattr(auth_module, "db_manager", manager)
    monkeypatch.setattr(api_main, "db_manager", manager)
    monkeypatch.setattr(transcript, "db_manager", manager)
    monkeypatch.setattr(cli, "_invite_db_manager", lambda: manager)
    yield manager
    manager.engine.dispose()


@pytest.fixture()
def people(monkeypatch):
    """Bearer token string → the claims Firebase would return for it."""
    registry = {"ada": dict(ADA), "bob": dict(BOB)}

    def _verify(token):
        if token not in registry:
            raise ValueError("unknown token")
        return dict(registry[token])

    monkeypatch.setattr(auth_module, "_verify_token", _verify)
    return registry


@pytest.fixture()
def smtp(monkeypatch):
    configure_access_env(monkeypatch)
    FakeSMTP.reset()
    monkeypatch.setattr(mailer, "_smtp_factory", FakeSMTP)
    return FakeSMTP


@pytest.fixture()
def client(db, people, smtp):
    return TestClient(api_main.app)


def _as(who: str) -> dict:
    return {"Authorization": f"Bearer {who}"}


def _row(db, email="ada@example.com"):
    with db.get_session() as session:
        row = session.query(AccessRequest).filter(AccessRequest.email == email).one_or_none()
        if row is None:
            return None
        return {
            c: getattr(row, c)
            for c in (
                "id",
                "email",
                "firebase_uid",
                "first_name",
                "last_name",
                "status",
                "decided_at",
                "decided_via",
                "last_notified_at",
            )
        }


def _users(db, email="ada@example.com"):
    with db.get_session() as session:
        return [
            (u.email, u.firebase_uid, u.display_name) for u in session.query(User).filter(User.email == email).all()
        ]


def _request_count(db) -> int:
    with db.get_session() as session:
        return session.query(AccessRequest).count()


def _path(url: str) -> str:
    parts = urlsplit(url)
    assert (parts.scheme, parts.netloc) == ("https", "shelfwright.app")
    return f"{parts.path}?{parts.query}"


def _submit(client, who="ada", **names):
    return client.post("/api/access-request", headers=_as(who), json={**NAMES, **names})


def _links_from_last_operator_mail(smtp) -> dict[str, str]:
    operator_mail = [m for m, _f, to in smtp.outbox() if to == ["operator@example.com"]]
    return decision_links(operator_mail[-1])


def _confirm(client, url: str):
    """Do what the operator does: open the link, then press the button on that page."""
    page = client.get(_path(url))
    assert page.status_code == 200, page.text
    token = page.text.split('name="t" value="', 1)[1].split('"', 1)[0]
    return client.post("/api/access-request/decision", data={"t": token})


# --- the workflow, end to end -----------------------------------------------------------


def test_submit_email_link_confirm_then_sign_in(client, db, smtp):
    # 1. A stranger: signed in with Google, not invited.
    assert client.get(PROBE, headers=_as("ada")).status_code == 403
    assert client.get("/api/access-request", headers=_as("ada")).json()["status"] == "none"

    # 2. They ask to join.
    r = _submit(client)
    assert r.status_code == 200 and r.json() == {"status": "pending"}
    row = _row(db)
    assert row["email"] == "ada@example.com"  # lowercased, from the token
    assert row["firebase_uid"] == "uid-ada"
    assert (row["first_name"], row["last_name"], row["status"]) == ("Ada", "Lovelace", "pending")
    assert row["decided_at"] is None and row["decided_via"] is None
    assert row["last_notified_at"] is not None
    assert _users(db) == []  # NOTHING is created until the operator approves
    assert client.get(PROBE, headers=_as("ada")).status_code == 403
    assert client.get("/api/access-request", headers=_as("ada")).json() == {"status": "pending"}

    # 3. Exactly one email, to the operator only.
    ((notice, _from, to),) = smtp.outbox()
    assert to == ["operator@example.com"]
    links = decision_links(notice)

    # 4. Opening the link (as a mail scanner would, repeatedly) changes nothing.
    for _ in range(3):
        page = client.get(_path(links["approve"]))
        assert page.status_code == 200 and "Ada Lovelace" in page.text
    assert _row(db)["status"] == "pending"
    assert _users(db) == []
    assert len(smtp.outbox()) == 1

    # 5. The operator confirms.
    done = _confirm(client, links["approve"])
    assert done.status_code == 200 and "Account created" in done.text
    row = _row(db)
    assert row["status"] == "approved" and row["decided_via"] == "link" and row["decided_at"] is not None
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]

    # 6. The requester (and only the requester) is told.
    assert [to for _m, _f, to in smtp.outbox()] == [["operator@example.com"], ["ada@example.com"]]
    # Both leave as the configured sender; only the requester's copy steers replies to the
    # operator inbox (nothing receives mail at the sender address).
    assert [sender for _m, sender, _to in smtp.outbox()] == ["access@shelfwright.app"] * 2
    assert [str(m["From"]) for m, _f, _to in smtp.outbox()] == ["Shelfwright <access@shelfwright.app>"] * 2
    assert [m["Reply-To"] and str(m["Reply-To"]) for m, _f, _to in smtp.outbox()] == [None, "operator@example.com"]

    # 7. They can sign in; the status endpoint agrees.
    assert client.get("/api/access-request", headers=_as("ada")).json()["status"] == "approved"
    assert client.get(PROBE, headers=_as("ada")).status_code == 200
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]  # sign-in created no second row


def test_decline_is_silent_final_and_indistinguishable_to_the_requester(client, db, smtp):
    _submit(client)
    pending_view = client.get("/api/access-request", headers=_as("ada")).json()
    links = _links_from_last_operator_mail(smtp)

    done = _confirm(client, links["decline"])
    assert done.status_code == 200 and "Request declined" in done.text
    row = _row(db)
    assert row["status"] == "declined" and row["decided_via"] == "link"
    assert _users(db) == []
    assert len(smtp.outbox()) == 1  # no email to the requester
    # Same answer, byte for byte, as while it was pending.
    assert client.get("/api/access-request", headers=_as("ada")).json() == pending_view
    assert client.get(PROBE, headers=_as("ada")).status_code == 403

    # The approve link from the same email must not flip it.
    page = client.get(_path(links["approve"]))
    assert "already <strong>declined</strong>" in page.text and "<form" not in page.text
    token = links["approve"].split("?t=", 1)[1]
    replay = client.post("/api/access-request/decision", data={"t": token})
    assert "already <strong>declined</strong>" in replay.text
    assert _row(db)["status"] == "declined"
    assert _users(db) == []
    assert len(smtp.outbox()) == 1

    # Re-submitting neither rewrites the decided row nor re-notifies — and the requester
    # cannot tell: both answers are byte-identical to the pending ones, even though the
    # stored names did not change.
    resubmit = _submit(client, first_name="Changed")
    assert resubmit.json() == {"status": "pending"}
    assert client.get("/api/access-request", headers=_as("ada")).json() == pending_view
    assert _row(db)["first_name"] == "Ada"
    assert len(smtp.outbox()) == 1


def test_resubmitting_looks_the_same_whether_pending_or_declined(client, db, smtp, people):
    """The adversarial-review oracle: change your name, read it back. A pending row is
    rewritten and a declined one is frozen, so NO stored field may be echoed."""
    people["bob"] = dict(BOB)
    _submit(client, "ada")
    _submit(client, "bob")
    assert cli.main(["access", "decline", "bob@example.com"]) == 0
    answers = {}
    for who in ("ada", "bob"):
        post = _submit(client, who, first_name="Renamed")
        get = client.get("/api/access-request", headers=_as(who))
        answers[who] = (post.status_code, post.json(), get.status_code, get.json(), sorted(get.headers))
    assert answers["ada"] == answers["bob"]
    assert _row(db, "ada@example.com")["first_name"] == "Renamed"  # pending: really rewritten
    assert _row(db, "bob@example.com")["first_name"] == "Ada"  # declined: really frozen


def test_decline_link_cannot_undo_an_approval_and_replays_send_nothing(client, db, smtp):
    _submit(client)
    links = _links_from_last_operator_mail(smtp)
    _confirm(client, links["approve"])
    assert len(smtp.outbox()) == 2

    for action in ("decline", "approve"):
        token = links[action].split("?t=", 1)[1]
        replay = client.post("/api/access-request/decision", data={"t": token})
        assert replay.status_code == 200 and "already <strong>approved</strong>" in replay.text
    assert _row(db)["status"] == "approved"
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]
    assert len(smtp.outbox()) == 2  # no second "you're in"


def test_revoked_account_is_not_resurrected_by_an_old_approve_link(client, db, smtp):
    """Operator approves, later deletes the user to revoke access: the still-unexpired
    approve link must not recreate the account."""
    _submit(client)
    links = _links_from_last_operator_mail(smtp)
    _confirm(client, links["approve"])
    with db.get_session() as session:
        session.query(User).filter(User.email == "ada@example.com").delete()

    token = links["approve"].split("?t=", 1)[1]
    replay = client.post("/api/access-request/decision", data={"t": token})
    assert "already <strong>approved</strong>" in replay.text
    assert _users(db) == []
    assert client.get(PROBE, headers=_as("ada")).status_code == 403
    # ...and they see the neutral state, not a "you're in" they cannot use.
    assert client.get("/api/access-request", headers=_as("ada")).json()["status"] == "pending"
    assert _submit(client).json()["status"] == "pending"
    assert _users(db) == []


# --- who can see and change what --------------------------------------------------------


def test_status_never_reveals_another_persons_request(client, db):
    _submit(client, "ada")
    assert client.get("/api/access-request", headers=_as("bob")).json() == {"status": "none"}
    assert client.get("/api/access-request?email=ada@example.com", headers=_as("bob")).json()["status"] == "none"


def test_unverified_email_cannot_request(client, db, people, smtp):
    people["ada"]["email_verified"] = False
    assert _submit(client).status_code == 403
    assert _request_count(db) == 0 and smtp.outbox() == []


def test_approval_creates_the_account_for_the_uid_that_asked_not_the_approver(client, db, smtp, people):
    """Nothing in the confirming request can choose whose account is created."""
    _submit(client)
    links = _links_from_last_operator_mail(smtp)
    token = links["approve"].split("?t=", 1)[1]
    r = client.post(
        "/api/access-request/decision",
        headers=_as("bob"),  # a different signed-in person pressing the button changes nothing
        data={"t": token, "email": "bob@example.com", "firebase_uid": "uid-bob", "uid": "uid-bob"},
    )
    assert r.status_code == 200
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]
    assert _users(db, "bob@example.com") == []


def test_an_existing_member_gets_approved_without_a_request_row(client, db, smtp):
    with db.get_session() as session:
        session.add(User(email="ada@example.com", firebase_uid="uid-ada"))
    assert _submit(client).json()["status"] == "approved"
    assert _request_count(db) == 0 and smtp.outbox() == []


def test_a_cli_invited_person_is_reported_approved_before_first_sign_in(client, db, smtp):
    assert cli.main(["user", "invite", "ada@example.com"]) == 0
    assert client.get("/api/access-request", headers=_as("ada")).json()["status"] == "approved"
    assert _submit(client).json()["status"] == "approved"
    assert _request_count(db) == 0 and smtp.outbox() == []


# --- resubmission, cooldown, cap --------------------------------------------------------


def test_resubmit_updates_names_but_does_not_renotify_inside_the_cooldown(client, db, smtp, people):
    _submit(client)
    first_id = _row(db)["id"]
    people["ada"]["uid"] = "uid-ada-2"  # same verified address, re-created Firebase account
    r = _submit(client, first_name="Augusta")
    assert r.json() == {"status": "pending"}
    row = _row(db)
    assert row["id"] == first_id and _request_count(db) == 1  # one request per email
    assert (row["first_name"], row["firebase_uid"]) == ("Augusta", "uid-ada-2")
    assert len(smtp.outbox()) == 1

    # Approval then binds to the uid that most recently proved the address.
    _confirm(client, _links_from_last_operator_mail(smtp)["approve"])
    assert _users(db) == [("ada@example.com", "uid-ada-2", "Augusta Lovelace")]


def test_resubmit_after_the_cooldown_notifies_again(db, smtp):
    identity = service.Identity("uid-ada", "ada@example.com")
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert service.submit(db, identity, "Ada", "L", notify=True, now=t0).notice is not None
    inside = t0 + service.NOTIFY_COOLDOWN - timedelta(minutes=1)
    assert service.submit(db, identity, "Ada", "L", notify=True, now=inside).notice is None
    after = t0 + service.NOTIFY_COOLDOWN + timedelta(minutes=1)
    again = service.submit(db, identity, "Ada", "L", notify=True, now=after)
    assert again.notice is not None and again.notice.email == "ada@example.com"
    assert _row(db)["last_notified_at"] == after


def test_requests_stored_while_mail_was_off_are_notified_once_it_is_on(db):
    identity = service.Identity("uid-ada", "ada@example.com")
    assert service.submit(db, identity, "Ada", "L", notify=False).notice is None
    assert _row(db)["last_notified_at"] is None  # no slot burned while mail was off
    assert service.submit(db, identity, "Ada", "L", notify=True).notice is not None


def test_request_stored_while_mail_was_off_is_notified_on_a_later_status_check(client, db, smtp, monkeypatch):
    """The requester's page has no form once a request exists, so the status poll must be
    what rescues it — driven here exactly as the browser would."""
    configure_access_env(monkeypatch, mail=False)
    assert _submit(client).json() == {"status": "pending"}
    assert client.get("/api/access-request", headers=_as("ada")).json() == {"status": "pending"}
    assert smtp.outbox() == [] and _row(db)["last_notified_at"] is None

    configure_access_env(monkeypatch)  # operator finishes the runbook
    assert client.get("/api/access-request", headers=_as("ada")).json() == {"status": "pending"}
    ((notice, _from, to),) = smtp.outbox()
    assert to == ["operator@example.com"] and _row(db)["last_notified_at"] is not None
    # ...exactly once: further reloads do not re-notify.
    for _ in range(3):
        client.get("/api/access-request", headers=_as("ada"))
    assert len(smtp.outbox()) == 1
    assert "Account created" in _confirm(client, decision_links(notice)["approve"]).text


def test_failed_notice_releases_its_slot_and_is_retried_after_the_pause(client, db, smtp):
    smtp.fail_with = OSError("network unreachable")
    assert _submit(client).json() == {"status": "pending"}
    row = _row(db)
    assert row["status"] == "pending" and row["last_notified_at"] is None  # slot handed back
    attempts = len(smtp.instances)

    # Mail is paused: reloading (or re-submitting) must not hammer the broken server.
    smtp.fail_with = None
    client.get("/api/access-request", headers=_as("ada"))
    _submit(client)
    assert len(smtp.instances) == attempts and smtp.outbox() == []
    assert _row(db)["last_notified_at"] is None  # and nothing was claimed meanwhile

    mailer.reset_breaker()  # the pause elapses
    client.get("/api/access-request", headers=_as("ada"))
    assert [to for _m, _f, to in smtp.outbox()] == [["operator@example.com"]]
    assert _row(db)["last_notified_at"] is not None


def test_a_failed_notice_does_not_use_up_the_daily_cap(client, db, smtp, people, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", "1")
    people["bob"] = dict(BOB)
    smtp.fail_with = OSError("down")
    _submit(client, "ada")
    smtp.fail_with = None
    mailer.reset_breaker()
    _submit(client, "bob")
    assert [to for _m, _f, to in smtp.outbox()] == [["operator@example.com"]]
    assert _row(db, "bob@example.com")["last_notified_at"] is not None


def test_requests_silenced_by_the_cap_are_notified_once_it_frees_up(db, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", "1")
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    a, b = service.Identity("ua", "a@example.com"), service.Identity("ub", "b@example.com")
    assert service.submit(db, a, "A", "A", notify=True, now=t0).notice is not None
    assert service.submit(db, b, "B", "B", notify=True, now=t0).notice is None
    assert service.get_status(db, b).unnotified is True
    assert service.claim_unnotified(db, b, now=t0 + timedelta(hours=1)) is None  # still capped
    job = service.claim_unnotified(db, b, now=t0 + timedelta(hours=25))
    assert job is not None and job.email == "b@example.com"
    assert service.get_status(db, b).unnotified is False
    # Looking never re-notifies an already-notified request, however old.
    assert service.claim_unnotified(db, a, now=t0 + timedelta(days=30)) is None


def test_release_only_clears_the_exact_claim_it_was_given(db):
    ada = service.Identity("uid-ada", "ada@example.com")
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    stale = service.submit(db, ada, "Ada", "L", notify=True, now=t0).notice
    later = t0 + service.NOTIFY_COOLDOWN + timedelta(minutes=1)
    fresh = service.submit(db, ada, "Ada", "L", notify=True, now=later).notice
    service.release_notice(db, stale)  # a late failure report for the OLD claim
    assert _row(db)["last_notified_at"] == later  # the newer, successful claim survives
    service.release_notice(db, fresh)
    assert _row(db)["last_notified_at"] is None


def test_a_declined_request_is_never_reported_unnotified_or_claimed(db):
    ada = service.Identity("uid-ada", "ada@example.com")
    service.submit(db, ada, "Ada", "L", notify=False)
    service.decide(db, _row(db)["id"], "decline", via="cli")
    assert service.get_status(db, ada) == service.StatusView("pending", unnotified=False)
    assert service.claim_unnotified(db, ada) is None


def test_confirm_page_states_that_no_sign_in_protects_it(client, db, smtp):
    _submit(client)
    page = client.get(_path(_links_from_last_operator_mail(smtp)["approve"]))
    assert "does not ask you to sign in" in page.text and "the link itself is the key" in page.text


def test_daily_cap_stops_notices_but_never_stops_storing(client, db, smtp, people, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", "2")
    for i in range(4):
        people[f"p{i}"] = {"uid": f"uid-{i}", "email": f"p{i}@example.com", "email_verified": True}
        assert _submit(client, f"p{i}").status_code == 200
    assert _request_count(db) == 4
    assert len(smtp.outbox()) == 2
    with db.get_session() as session:
        notified = session.query(AccessRequest).filter(AccessRequest.last_notified_at.isnot(None)).count()
    assert notified == 2
    # The notice tells the operator about the others waiting.
    assert "Other requests still pending: 1" in smtp.outbox()[1][0].get_content()


def test_cap_window_rolls_off_after_24_hours(db, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", "1")
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    a, b = service.Identity("ua", "a@example.com"), service.Identity("ub", "b@example.com")
    assert service.submit(db, a, "A", "A", notify=True, now=t0).notice is not None
    assert service.submit(db, b, "B", "B", notify=True, now=t0 + timedelta(hours=1)).notice is None
    assert service.submit(db, b, "B", "B", notify=True, now=t0 + timedelta(hours=25)).notice is not None


# --- races -------------------------------------------------------------------------------


def _in_threads(fn, n):
    results, errors = [], []
    barrier = threading.Barrier(n)

    def _run(i):
        try:
            barrier.wait(5)
            results.append(fn(i))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_run, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert errors == []
    return results


def test_concurrent_submits_make_one_row_and_one_notice(db):
    identity = service.Identity("uid-ada", "ada@example.com")
    results = _in_threads(lambda i: service.submit(db, identity, "Ada", f"L{'x' * i}", notify=True), 8)
    assert _request_count(db) == 1
    assert sum(1 for r in results if r.notice is not None) == 1
    assert {r.status for r in results} == {"pending"}


def test_concurrent_submits_from_different_people_cannot_overshoot_the_cap(db, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_DAILY_EMAIL_CAP", "3")
    results = _in_threads(
        lambda i: service.submit(db, service.Identity(f"u{i}", f"p{i}@example.com"), "A", "B", notify=True), 10
    )
    assert _request_count(db) == 10
    assert sum(1 for r in results if r.notice is not None) == 3


def test_concurrent_approvals_create_exactly_one_account(db):
    identity = service.Identity("uid-ada", "ada@example.com")
    service.submit(db, identity, "Ada", "Lovelace", notify=False)
    rid = _row(db)["id"]
    results = _in_threads(lambda i: service.decide(db, rid, "approve", via="link"), 8)
    assert sorted(r.outcome for r in results) == ["already_approved"] * 7 + ["approved"]
    assert sum(1 for r in results if r.changed) == 1  # → exactly one "you're in" email
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]


def test_racing_approve_and_decline_settle_on_one_outcome(db):
    identity = service.Identity("uid-ada", "ada@example.com")
    service.submit(db, identity, "Ada", "Lovelace", notify=False)
    rid = _row(db)["id"]
    results = _in_threads(lambda i: service.decide(db, rid, "approve" if i % 2 else "decline", via="link"), 8)
    winners = [r for r in results if r.changed]
    assert len(winners) == 1
    final = _row(db)["status"]
    assert final == winners[0].outcome
    assert {r.outcome for r in results if not r.changed} == {f"already_{final}"}
    assert len(_users(db)) == (1 if final == "approved" else 0)


# --- collisions with accounts that already exist ------------------------------------------


def _pending(db, uid="uid-ada", email="ada@example.com"):
    service.submit(db, service.Identity(uid, email), "Ada", "Lovelace", notify=False)
    return _row(db, email)["id"]


def test_approving_someone_who_already_has_an_invited_row_keeps_that_single_row(client, db, smtp):
    """An invited (uid NULL) users row appearing while the request is pending — inserted
    directly here, because `librarian user invite` now closes the request itself."""
    rid = _pending(db)
    with db.get_session() as session:
        session.add(User(email="ada@example.com", display_name="Countess"))
    result = service.decide(db, rid, "approve", via="link")
    assert result.outcome == "approved"
    assert _row(db)["status"] == "approved"
    assert _users(db) == [("ada@example.com", None, "Countess")]  # untouched; claim-by-email links it
    assert client.get(PROBE, headers=_as("ada")).status_code == 200
    assert _users(db) == [("ada@example.com", "uid-ada", "Countess")]


def test_approving_when_the_email_belongs_to_a_different_uid_is_a_conflict(client, db, smtp):
    """uid rotation: users.email is taken by another Google uid. Saying "approved" would be
    a lie — nothing is created, the request stays pending, the operator is told."""
    _submit(client)
    with db.get_session() as session:
        session.add(User(email="ada@example.com", firebase_uid="uid-OLD", display_name="Old"))
    links = _links_from_last_operator_mail(smtp)
    done = _confirm(client, links["approve"])
    assert done.status_code == 409 and "still pending" in done.text
    row = _row(db)
    assert row["status"] == "pending" and row["decided_at"] is None and row["decided_via"] is None
    assert _users(db) == [("ada@example.com", "uid-OLD", "Old")]
    assert len(smtp.outbox()) == 1  # no "you're in"


def test_approving_when_the_uid_belongs_to_another_email_is_a_conflict(db):
    rid = _pending(db)
    with db.get_session() as session:
        session.add(User(email="someone-else@example.com", firebase_uid="uid-ada"))
    result = service.decide(db, rid, "approve", via="cli")
    assert result.outcome == "conflict" and result.request.status == "pending"
    assert _row(db)["status"] == "pending"
    assert _users(db) == []
    assert _users(db, "someone-else@example.com") == [("someone-else@example.com", "uid-ada", None)]


def test_decide_unknown_request_and_unknown_action(db):
    assert service.decide(db, uuid4(), "approve", via="cli").outcome == "not_found"
    with pytest.raises(ValueError):
        service.decide(db, uuid4(), "delete", via="cli")


def test_status_check_constraint_rejects_unknown_states(db):
    with pytest.raises(IntegrityError), db.get_session() as session:
        session.add(AccessRequest(email="x@example.com", firebase_uid="u", first_name="X", last_name="Y", status="?"))


# --- invariants --------------------------------------------------------------------------


def test_no_db_session_is_open_while_email_is_being_sent(client, db, smtp, monkeypatch):
    """ADR-059: a slow SMTP server must never hold a pooled connection / open transaction."""
    seen = []

    class Probe(FakeSMTP):
        def login(self, username, password):
            seen.append(db.open_sessions)
            super().login(username, password)

    monkeypatch.setattr(mailer, "_smtp_factory", Probe)
    _submit(client)
    _confirm(client, _links_from_last_operator_mail(smtp)["approve"])
    assert cli.main(["access", "list"]) == 0
    assert seen == [0, 0]  # operator notice, requester notice


def test_submission_survives_a_dead_mail_server(client, db, smtp):
    smtp.fail_with = OSError("network unreachable")
    r = _submit(client)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert _row(db)["status"] == "pending"
    assert smtp.outbox() == []


def test_inviting_someone_with_a_pending_request_closes_it_so_revocation_sticks(client, db, smtp, capsys):
    """Otherwise: invite → later delete the user to revoke → the old, still-valid Approve
    link (request still pending) would re-create the account."""
    _submit(client)
    links = _links_from_last_operator_mail(smtp)
    assert cli.main(["user", "invite", "ada@example.com"]) == 0
    row = _row(db)
    assert row["status"] == "approved" and row["decided_via"] == "cli"
    assert _users(db) == [("ada@example.com", None, None)]  # the invite's own row; no duplicate
    assert cli.main(["access", "list"]) == 0
    assert "No pending access requests." in capsys.readouterr().out

    with db.get_session() as session:  # operator revokes
        session.query(User).filter(User.email == "ada@example.com").delete()
    replay = client.post("/api/access-request/decision", data={"t": links["approve"].split("?t=", 1)[1]})
    assert "already <strong>approved</strong>" in replay.text
    assert cli.main(["access", "approve", "ada@example.com"]) == 0
    assert _users(db) == []
    assert client.get(PROBE, headers=_as("ada")).status_code == 403


# --- pre-migration schema (CLAUDE.md rule 11) ---------------------------------------------


@pytest.fixture()
def no_access_table(db_url):
    """Mirror prod BEFORE the migration: the table genuinely does not exist."""
    engine = create_engine(db_url)
    AccessRequest.__table__.drop(engine)
    try:
        yield
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS access_requests"))
        AccessRequest.__table__.create(engine)
        engine.dispose()


def test_missing_table_degrades_to_503_and_never_breaks_the_existing_gate(client, db, smtp, no_access_table, capsys):
    with db.get_session() as session:
        session.add(User(email="bob@example.com", firebase_uid="uid-bob"))

    # Existing behaviour is untouched: members get in, strangers get the same 403.
    assert client.get(PROBE, headers=_as("bob")).status_code == 200
    assert client.get(PROBE, headers=_as("ada")).status_code == 403
    assert client.get("/api/history", headers=_as("bob")).status_code == 200

    # New endpoints answer 503, not 500.
    assert client.get("/api/access-request", headers=_as("ada")).status_code == 503
    assert _submit(client).status_code == 503
    from agentic_librarian.access import tokens
    from test.access_fakes import SIGNING_SECRET

    token = tokens.sign(uuid4(), "approve", secret=SIGNING_SECRET)
    assert client.get(f"/api/access-request/decision?t={token}").status_code == 503
    assert client.post("/api/access-request/decision", data={"t": token}).status_code == 503
    assert smtp.outbox() == []

    # The CLI explains instead of tracebacking.
    assert cli.main(["access", "list"]) == 1
    assert cli.main(["access", "approve", "ada@example.com"]) == 1
    assert "alembic upgrade head" in capsys.readouterr().err
    # The pre-existing invite command does not depend on the new table.
    assert cli.main(["user", "invite", "carol@example.com"]) == 0


def test_table_is_usable_again_after_the_fixture_restores_it(client, db, smtp):
    """Guards the fixture above: a botched restore would poison every later test."""
    assert _submit(client).status_code == 200
    assert _row(db)["status"] == "pending"


# --- operator CLI: the same code path as the link ------------------------------------------


def test_cli_list_approve_runs_the_same_decision_and_emails_the_requester(client, db, smtp, capsys):
    _submit(client)
    people_out = capsys.readouterr()
    assert cli.main(["access", "list"]) == 0
    listing = capsys.readouterr().out
    assert "ada@example.com" in listing and "Ada Lovelace" in listing
    assert people_out.out == ""

    assert cli.main(["access", "approve", "ADA@example.com"]) == 0
    out = capsys.readouterr().out
    assert "Approved ada@example.com" in out and "They were emailed" in out
    row = _row(db)
    assert row["status"] == "approved" and row["decided_via"] == "cli" and row["decided_at"] is not None
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]
    assert [to for _m, _f, to in smtp.outbox()] == [["operator@example.com"], ["ada@example.com"]]
    assert client.get(PROBE, headers=_as("ada")).status_code == 200

    # The emailed approve link now reports the CLI's decision instead of acting twice.
    links = _links_from_last_operator_mail(smtp)
    assert "already <strong>approved</strong>" in client.get(_path(links["approve"])).text
    assert cli.main(["access", "approve", "ada@example.com"]) == 0
    assert "already approved" in capsys.readouterr().out
    assert len(smtp.outbox()) == 2
    assert cli.main(["access", "list"]) == 0
    assert "No pending access requests." in capsys.readouterr().out


def test_cli_approve_without_mail_config_says_the_requester_was_not_emailed(client, db, smtp, capsys, monkeypatch):
    _submit(client)
    configure_access_env(monkeypatch, mail=False)
    assert cli.main(["access", "approve", "ada@example.com"]) == 0
    assert "NOT emailed" in capsys.readouterr().out
    assert _users(db) == [("ada@example.com", "uid-ada", "Ada Lovelace")]
    assert len(smtp.outbox()) == 1


def test_cli_decline_then_approve_does_not_flip(client, db, smtp, capsys):
    _submit(client)
    assert cli.main(["access", "decline", "ada@example.com"]) == 0
    assert _row(db)["status"] == "declined" and _row(db)["decided_via"] == "cli"
    assert cli.main(["access", "approve", "ada@example.com"]) == 0
    out = capsys.readouterr().out
    assert "already declined" in out and "librarian user invite ada@example.com" in out
    assert _row(db)["status"] == "declined"
    assert _users(db) == []
    assert len(smtp.outbox()) == 1


def test_cli_unknown_email_and_bad_input(db, capsys):
    assert cli.main(["access", "approve", "nobody@example.com"]) == 1
    assert "no access request" in capsys.readouterr().err
    assert cli.main(["access", "approve", "not-an-email"]) == 2
    assert cli.main(["access"]) == 2
    assert _request_count(db) == 0
