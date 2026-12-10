"""Outbound mail for access requests (GH #165): config fails closed, messages cannot be
header-injected, the SMTP conversation is TLS + bounded, and nothing secret is logged."""

import logging
import smtplib
import threading
import time

import pytest

from agentic_librarian.access import mailer
from test.access_fakes import GMAIL_ENV, MAIL_ENV, FakeSMTP, clear_access_env, configure_access_env

ENV = MAIL_ENV
# Captured at import, before the suite-wide "no real SMTP" fixture swaps the seam out.
_PRODUCTION_FACTORY = mailer._smtp_factory


@pytest.fixture()
def mail_env(monkeypatch):
    configure_access_env(monkeypatch, signing=False)


@pytest.fixture()
def gmail_env(monkeypatch):
    clear_access_env(monkeypatch)
    for key, value in GMAIL_ENV.items():
        monkeypatch.setenv(key, value)


@pytest.fixture()
def fake_smtp(monkeypatch):
    FakeSMTP.reset()
    monkeypatch.setattr(mailer, "_smtp_factory", FakeSMTP)
    yield FakeSMTP
    if FakeSMTP.block is not None:
        FakeSMTP.block.set()


# --- configuration -----------------------------------------------------------------


def test_relay_env_loads_with_the_sender_from_its_own_setting(mail_env):
    cfg = mailer.load_mail_config()
    assert cfg is not None
    assert (cfg.host, cfg.port) == ("smtp.resend.com", 465)
    assert cfg.username == "resend"
    assert cfg.mail_from == "access@shelfwright.app"
    assert cfg.notify_to == "operator@example.com"
    assert cfg.base_url == "https://shelfwright.app"


def test_gmail_env_falls_back_to_the_login_address_and_gmail_tls_defaults(gmail_env):
    cfg = mailer.load_mail_config()
    assert cfg is not None
    assert (cfg.host, cfg.port) == ("smtp.gmail.com", 465)
    assert cfg.username == "shelfwright.app@gmail.com"
    assert cfg.mail_from == "shelfwright.app@gmail.com"
    assert cfg.notify_to == "operator@example.com"
    assert cfg.base_url == "https://shelfwright.app"


def test_explicit_sender_wins_over_an_address_shaped_login(gmail_env, monkeypatch):
    monkeypatch.setenv("ACCESS_REQUEST_MAIL_FROM", "Access@Shelfwright.app")
    cfg = mailer.load_mail_config()
    assert cfg.mail_from == "access@shelfwright.app"
    assert cfg.username == "shelfwright.app@gmail.com"


@pytest.mark.parametrize(
    "mail_from",
    [
        "access@shelfwright.app\r\nBcc: attacker@evil.example",
        "access@shelfwright.app\nBcc: attacker@evil.example",
        "access@shelfwright.app, attacker@evil.example",
        "Shelfwright <access@shelfwright.app>",  # the display name is fixed in code
        "access@shelfwright",
        "@shelfwright.app",
        "access",
        "acc\u00e9ss@shelfwright.app",
    ],
)
@pytest.mark.parametrize("env_fixture", ["mail_env", "gmail_env"])
def test_malformed_sender_means_mail_is_off_even_when_the_login_is_an_address(
    request, monkeypatch, env_fixture, mail_from
):
    """A sender that is set but wrong is a misconfiguration, not a cue to fall back: mail
    must never go out under an address the operator did not choose."""
    request.getfixturevalue(env_fixture)
    monkeypatch.setenv("ACCESS_REQUEST_MAIL_FROM", mail_from)
    assert mailer.load_mail_config() is None


@pytest.mark.parametrize("username", ["resend\r\nX: y", "re send", "resend\x07", "r\u00e9s", "x" * 255])
def test_login_name_with_whitespace_or_control_characters_means_mail_is_off(mail_env, monkeypatch, username):
    monkeypatch.setenv("SMTP_USERNAME", username)
    assert mailer.load_mail_config() is None


def test_relay_login_without_a_host_is_off_rather_than_defaulting_to_gmail(mail_env, monkeypatch):
    """The Gmail host default exists for the Gmail login. A relay API key must not be
    offered to smtp.gmail.com because SMTP_HOST went missing."""
    monkeypatch.delenv("SMTP_HOST")
    assert mailer.load_mail_config() is None


@pytest.mark.parametrize("missing", sorted(ENV))
def test_any_missing_setting_means_mail_is_off(mail_env, monkeypatch, missing):
    monkeypatch.delenv(missing)
    assert mailer.load_mail_config() is None
    monkeypatch.setenv(missing, "   ")
    assert mailer.load_mail_config() is None


@pytest.mark.parametrize(
    "base_url",
    [
        "http://shelfwright.app",  # links carry bearer tokens: https only
        "shelfwright.app",
        "https://",
        "https://shelfwright.app/some/path",
        "https://shelfwright.app?x=1",
        "https://user:pw@shelfwright.app",
        "javascript:alert(1)",
        "https://shelf wright.app",
        "https://[::1]:8443",  # would be rebuilt without its brackets
    ],
)
def test_unsafe_base_url_means_mail_is_off(mail_env, monkeypatch, base_url):
    monkeypatch.setenv("APP_BASE_URL", base_url)
    assert mailer.load_mail_config() is None


@pytest.mark.parametrize("base_url", ["https://shelfwright.app/", "http://localhost:8000", "http://127.0.0.1:8000/"])
def test_base_url_is_normalised_without_trailing_slash(mail_env, monkeypatch, base_url):
    monkeypatch.setenv("APP_BASE_URL", base_url)
    assert mailer.load_mail_config().base_url == base_url.rstrip("/")


@pytest.mark.parametrize(
    ("env_fixture", "var"),
    [
        ("mail_env", "ACCESS_REQUEST_MAIL_FROM"),
        ("mail_env", "ACCESS_REQUEST_NOTIFY_TO"),
        ("gmail_env", "SMTP_USERNAME"),
        ("gmail_env", "ACCESS_REQUEST_NOTIFY_TO"),
    ],
)
def test_non_plain_address_in_config_means_mail_is_off(request, monkeypatch, env_fixture, var):
    request.getfixturevalue(env_fixture)
    monkeypatch.setenv(var, "a@example.com, attacker@evil.example")
    assert mailer.load_mail_config() is None


@pytest.mark.parametrize("host", ["smtp.resend.com evil.example", "smtp.resend.com\r\nevil.example"])
def test_host_with_whitespace_means_mail_is_off(mail_env, monkeypatch, host):
    monkeypatch.setenv("SMTP_HOST", host)
    assert mailer.load_mail_config() is None


def test_bad_port_means_mail_is_off(mail_env, monkeypatch):
    monkeypatch.setenv("SMTP_PORT", "not-a-port")
    assert mailer.load_mail_config() is None


def test_mail_config_repr_never_shows_the_password(mail_env):
    cfg = mailer.load_mail_config()
    assert "app-password-123456" not in repr(cfg)
    assert "app-password-123456" not in str(cfg)


# --- message construction ----------------------------------------------------------


def _notice(cfg, **overrides):
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "approve_url": "https://shelfwright.app/api/access-request/decision?t=APPROVE",
        "decline_url": "https://shelfwright.app/api/access-request/decision?t=DECLINE",
        "other_pending": 2,
    }
    fields.update(overrides)
    return mailer.build_operator_notice(cfg, **fields)


def test_operator_notice_goes_to_the_operator_only_with_both_links(mail_env):
    cfg = mailer.load_mail_config()
    msg = _notice(cfg)
    assert msg["To"] == "operator@example.com"
    assert str(msg["From"]) == "Shelfwright <access@shelfwright.app>"
    # No Reply-To on the notice: the only useful target would be the requester, and no
    # requester-controlled value may sit in a header.
    assert msg["Cc"] is None and msg["Bcc"] is None and msg["Reply-To"] is None
    assert msg["Sender"] is None and msg["Return-Path"] is None
    assert "Ada Lovelace" in msg["Subject"]
    assert msg.get_content_type() == "text/plain"  # no HTML part: nothing to inject markup into
    body = msg.get_content()
    assert "Ada Lovelace" in body and "ada@example.com" in body
    assert "https://shelfwright.app/api/access-request/decision?t=APPROVE" in body
    assert "https://shelfwright.app/api/access-request/decision?t=DECLINE" in body
    assert "librarian access approve ada@example.com" in body
    assert "2" in body and "librarian access list" in body


def test_notice_footer_says_the_link_is_the_credential(mail_env):
    """The decision page is not sign-in gated; the operator must be told where it matters."""
    body = _notice(mailer.load_mail_config()).get_content()
    assert "Anyone with these links can decide this request" in body
    assert "no sign-in is asked for" in body and "Do not forward this email." in body


@pytest.mark.parametrize("field", ["first_name", "last_name"])
def test_crlf_in_a_name_cannot_add_a_header(mail_env, field):
    """Even if validation were bypassed, the message layer refuses to fold a name into a
    new header — an injected Bcc would leak the signed approve link."""
    cfg = mailer.load_mail_config()
    with pytest.raises(ValueError):
        _notice(cfg, **{field: "Ada\r\nBcc: attacker@evil.example"})


def test_operator_notice_wire_format_has_exactly_the_expected_headers(mail_env):
    cfg = mailer.load_mail_config()
    wire = _notice(cfg).as_bytes()
    head = wire.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in wire else wire.split(b"\n\n", 1)[0]
    names = sorted(line.split(b":", 1)[0].lower() for line in head.splitlines() if line[:1] not in (b" ", b"\t"))
    assert names == sorted(
        [b"from", b"to", b"subject", b"date", b"message-id", b"content-type", b"content-transfer-encoding"]
        + [b"mime-version"]
    )


def test_approved_notice_wire_format_adds_only_reply_to(mail_env):
    cfg = mailer.load_mail_config()
    wire = mailer.build_approved_notice(cfg, to_email="ada@example.com").as_bytes()
    head = wire.split(b"\n\n", 1)[0]
    names = sorted(line.split(b":", 1)[0].lower() for line in head.splitlines() if line[:1] not in (b" ", b"\t"))
    assert names == sorted(
        [b"from", b"to", b"reply-to", b"subject", b"date", b"message-id", b"content-type"]
        + [b"content-transfer-encoding", b"mime-version"]
    )


def test_links_survive_the_wire_encoding_and_messages_carry_date_and_id(mail_env):
    """A ~150-char signed URL forces a transfer encoding that wraps lines; what a mail
    client decodes must still be the exact link. Date/Message-ID keep us out of spam."""
    import email
    from email import policy

    cfg = mailer.load_mail_config()
    long_token = "v1." + "a" * 32 + ".approve.1797456656." + "B" * 43
    url = f"https://shelfwright.app/api/access-request/decision?t={long_token}"
    msg = _notice(cfg, approve_url=url, first_name="Zoë", last_name="O'Brien-Smith")
    received = email.message_from_bytes(msg.as_bytes(), policy=policy.default)
    assert f"Approve: {url}\n" in received.get_content()
    assert "Zoë O'Brien-Smith" in received.get_content()
    assert "Zoë O'Brien-Smith" in received["Subject"]
    assert received["Date"] is not None
    assert received["Message-ID"].endswith("@shelfwright.app>")


def test_gmail_fallback_messages_are_from_the_login_address(gmail_env):
    cfg = mailer.load_mail_config()
    msg = _notice(cfg)
    assert str(msg["From"]) == "Shelfwright <shelfwright.app@gmail.com>"
    assert msg["Message-ID"].endswith("@gmail.com>")
    approved = mailer.build_approved_notice(cfg, to_email="ada@example.com")
    assert str(approved["From"]) == "Shelfwright <shelfwright.app@gmail.com>"
    assert str(approved["Reply-To"]) == "operator@example.com"


def test_approved_notice_goes_only_to_the_requester_and_carries_no_requester_text(mail_env):
    cfg = mailer.load_mail_config()
    msg = mailer.build_approved_notice(cfg, to_email="ada@example.com")
    assert msg["To"] == "ada@example.com"
    assert str(msg["From"]) == "Shelfwright <access@shelfwright.app>"
    # Nothing receives mail at the sender address; a new user's reply must reach the operator.
    assert str(msg["Reply-To"]) == "operator@example.com"
    assert msg["Cc"] is None and msg["Bcc"] is None
    assert msg["Sender"] is None and msg["Return-Path"] is None
    assert msg["Subject"] == "You're in: Shelfwright access approved"
    assert "https://shelfwright.app" in msg.get_content()
    assert "ada" not in msg.get_content().lower()
    assert msg.get_content_type() == "text/plain"


@pytest.mark.parametrize("bad", ["a@example.com\r\nBcc: x@evil.example", "a@example.com, x@evil.example", "nope"])
def test_approved_notice_refuses_a_non_plain_recipient(mail_env, bad):
    cfg = mailer.load_mail_config()
    with pytest.raises(ValueError):
        mailer.build_approved_notice(cfg, to_email=bad)


# --- sending -----------------------------------------------------------------------


def test_send_uses_tls_a_timeout_and_an_explicit_envelope(mail_env, fake_smtp):
    cfg = mailer.load_mail_config()
    assert mailer.send_bounded(cfg, _notice(cfg)) is True
    (smtp,) = fake_smtp.instances
    assert (smtp.host, smtp.port) == ("smtp.resend.com", 465)
    assert smtp.timeout == mailer.SMTP_TIMEOUT_SECONDS
    # Given explicitly so smtplib never calls socket.getfqdn() (untimed reverse DNS).
    assert smtp.local_hostname == "shelfwright.app"
    assert smtp.context is not None and smtp.context.check_hostname is True
    assert smtp.logins == [("resend", "app-password-123456")]
    ((_msg, from_addr, to_addrs),) = smtp.sent
    # Envelope is passed explicitly — never derived from (attacker-influenced) headers.
    # The sender is the configured address, never the relay's login name.
    assert from_addr == "access@shelfwright.app"
    assert to_addrs == ["operator@example.com"]


def test_approved_notice_envelope_is_sender_to_requester_only_despite_reply_to(mail_env, fake_smtp):
    """Reply-To is a header for the reader; it must not become an envelope recipient."""
    cfg = mailer.load_mail_config()
    assert mailer.send_bounded(cfg, mailer.build_approved_notice(cfg, to_email="ada@example.com")) is True
    ((msg, from_addr, to_addrs),) = fake_smtp.outbox()
    assert from_addr == "access@shelfwright.app"
    assert to_addrs == ["ada@example.com"]
    assert str(msg["Reply-To"]) == "operator@example.com"


def test_gmail_fallback_sends_with_the_login_address_as_envelope_sender(gmail_env, fake_smtp):
    cfg = mailer.load_mail_config()
    assert mailer.send_bounded(cfg, _notice(cfg)) is True
    (smtp,) = fake_smtp.instances
    assert (smtp.host, smtp.port) == ("smtp.gmail.com", 465)
    assert smtp.logins == [("shelfwright.app@gmail.com", "app-password-123456")]
    ((_msg, from_addr, to_addrs),) = smtp.sent
    assert from_addr == "shelfwright.app@gmail.com"
    assert to_addrs == ["operator@example.com"]


def test_default_factory_is_implicit_tls_smtp():
    """The seam must default to SMTP_SSL — plain smtplib.SMTP would send the app password
    in clear text unless STARTTLS were remembered."""
    assert _PRODUCTION_FACTORY is smtplib.SMTP_SSL


def test_suite_guard_blocks_real_smtp_by_default(mail_env):
    """Without an explicit fake, a send must fail closed (conftest guard), not dial out."""
    cfg = mailer.load_mail_config()
    assert mailer.send_bounded(cfg, _notice(cfg)) is False


@pytest.mark.parametrize(
    "error",
    [
        smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted"),
        TimeoutError("timed out"),
        OSError("network unreachable"),
        smtplib.SMTPServerDisconnected("gone"),
    ],
)
def test_send_failure_returns_false_and_never_logs_secrets(mail_env, fake_smtp, caplog, error):
    fake_smtp.fail_with = error
    cfg = mailer.load_mail_config()
    with caplog.at_level(logging.DEBUG):
        assert mailer.send_bounded(cfg, _notice(cfg)) is False
    assert any(r.levelno >= logging.ERROR for r in caplog.records)  # loud for the operator
    assert "app-password-123456" not in caplog.text
    assert "t=APPROVE" not in caplog.text and "t=DECLINE" not in caplog.text


def test_outcome_distinguishes_sent_definitely_not_sent_and_still_in_flight(mail_env, fake_smtp):
    cfg = mailer.load_mail_config()
    assert mailer.send_outcome(cfg, _notice(cfg)) == mailer.SENT
    fake_smtp.block = threading.Event()
    assert mailer.send_outcome(cfg, _notice(cfg), wait_seconds=0.1) == mailer.UNKNOWN
    fake_smtp.block.set()
    deadline = time.monotonic() + 5
    while mailer.in_flight() and time.monotonic() < deadline:
        time.sleep(0.02)
    fake_smtp.block = None
    fake_smtp.fail_with = OSError("down")
    assert mailer.send_outcome(cfg, _notice(cfg)) == mailer.NOT_SENT


def test_a_failure_pauses_mail_then_it_resumes(mail_env, fake_smtp, monkeypatch):
    cfg = mailer.load_mail_config()
    fake_smtp.fail_with = smtplib.SMTPAuthenticationError(535, b"no")
    assert mailer.available()
    assert mailer.send_outcome(cfg, _notice(cfg)) == mailer.NOT_SENT
    assert not mailer.available()
    fake_smtp.fail_with = None
    attempts = len(fake_smtp.instances)
    # Paused: refused without touching the network, even though the server is fine again.
    assert mailer.send_outcome(cfg, _notice(cfg)) == mailer.NOT_SENT
    assert len(fake_smtp.instances) == attempts
    real = time.monotonic
    monkeypatch.setattr(mailer.time, "monotonic", lambda: real() + mailer.BREAKER_SECONDS + 1)
    assert mailer.available()
    assert mailer.send_outcome(cfg, _notice(cfg)) == mailer.SENT


def test_hung_smtp_server_cannot_stall_the_caller(mail_env, fake_smtp, caplog):
    fake_smtp.block = threading.Event()
    cfg = mailer.load_mail_config()
    started = time.monotonic()
    with caplog.at_level(logging.WARNING):
        assert mailer.send_bounded(cfg, _notice(cfg), wait_seconds=0.2) is False
    assert time.monotonic() - started < 2
    assert "app-password-123456" not in caplog.text


def test_backlog_of_hung_sends_is_capped_so_threads_cannot_pile_up(mail_env, fake_smtp):
    """With SMTP hung, further sends are dropped (and reported) rather than queued without
    bound — a flood of requests must not turn into a flood of stuck threads."""
    fake_smtp.block = threading.Event()
    cfg = mailer.load_mail_config()
    for _ in range(mailer.MAX_IN_FLIGHT):
        assert mailer.send_bounded(cfg, _notice(cfg), wait_seconds=0.05) is False
    before = len(fake_smtp.instances)
    started = time.monotonic()
    assert mailer.send_bounded(cfg, _notice(cfg), wait_seconds=5) is False
    assert time.monotonic() - started < 1  # refused immediately, did not wait or enqueue
    fake_smtp.block.set()
    deadline = time.monotonic() + 5
    while mailer.in_flight() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert mailer.in_flight() == 0
    assert len(fake_smtp.instances) <= max(before, mailer.MAX_IN_FLIGHT)
    fake_smtp.block = None
    assert mailer.send_bounded(cfg, _notice(cfg)) is True  # recovers once the backlog drains
