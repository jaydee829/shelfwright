"""Outbound email for access requests (GH #165, ADR-065) — stdlib smtplib over implicit
TLS to an authenticated SMTP relay (Resend in production; Gmail with an app password is the
documented alternative).

Three properties matter more than delivery itself:

* **Off = off.** Any missing or malformed setting yields ``None`` from
  ``load_mail_config`` and nothing is sent. Requests are still stored. That includes the
  sender: a relay's login name is not an address, so the From address is its own setting
  and mail without a valid one is not configured.
* **Nothing requester-controlled can shape the envelope.** Recipients are passed to SMTP
  explicitly; headers are built with ``EmailMessage``, which refuses CR/LF.
* **A sick SMTP server cannot hurt the app.** Sends run on a tiny dedicated pool with
  socket timeouts, the caller waits a bounded time, and the backlog is capped.

The send happens INSIDE the request rather than after the response: Cloud Run throttles
CPU once a response is returned, so a post-response background send could stall
indefinitely.
"""

from __future__ import annotations

import concurrent.futures
import logging
import os
import re
import smtplib
import ssl
import threading
import time
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import NamedTuple
from urllib.parse import urlsplit

from agentic_librarian.access.names import InvalidEmailError, clean_email

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 10
# How long a request waits for its notification before answering anyway.
SEND_WAIT_SECONDS = 15
MAX_IN_FLIGHT = 4
_DEFAULT_HOST = "smtp.gmail.com"
_DEFAULT_PORT = 465
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}

# A login name is either an address (Gmail) or a fixed word (Resend's is "resend").
# Printable ASCII without spaces covers both and keeps control characters out of the config.
_LOGIN_NAME_RE = re.compile(r"[\x21-\x7e]{1,254}")

# Seam for tests. Implicit TLS (SMTP_SSL), never plain SMTP: the password or API key must
# not cross the wire unless the TLS handshake (with hostname verification) succeeded first.
_smtp_factory = smtplib.SMTP_SSL

# Separate from the request threadpools on purpose: hung sends can occupy at most these
# two threads, never the workers that serve users.
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="access-mail")
_in_flight = 0
_in_flight_lock = threading.Lock()

SENT, NOT_SENT, UNKNOWN = "sent", "not_sent", "unknown"
# After any failed send, mail pauses for this long (per process). A failed notice hands
# its slot back so it can be retried later; without the pause, that would let anyone loop
# submissions into an SMTP-attempt (and failed-login) storm while mail is broken.
BREAKER_SECONDS = 300
_breaker_open_until = 0.0


class MailConfig(NamedTuple):
    """Resolved SMTP + link settings. Only ever built complete (see ``load_mail_config``)."""

    host: str
    port: int
    username: str
    password: str
    mail_from: str
    notify_to: str
    base_url: str

    def __repr__(self) -> str:
        # NamedTuple's default repr would print the password into any log or traceback.
        return (
            f"MailConfig(host={self.host!r}, port={self.port!r}, username={self.username!r}, "
            f"password='***', mail_from={self.mail_from!r}, notify_to={self.notify_to!r}, "
            f"base_url={self.base_url!r})"
        )

    __str__ = __repr__


def _clean_base_url(raw: str) -> str | None:
    """Origin-only https URL (http allowed for localhost dev), or None.

    Decision links are built from this and carry bearer tokens, so it is configuration,
    never the request's Host header — a spoofed Host must not be able to point the
    operator's Approve link at someone else's server."""
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return None
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        return None
    # ":" in the host = an IPv6 literal, which would need re-bracketing; not supported.
    if not host or ":" in host or any(ch.isspace() for ch in raw):
        return None
    if parts.scheme != "https" and not (parts.scheme == "http" and host in _LOCAL_HOSTS):
        return None
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def load_mail_config() -> MailConfig | None:
    """Read mail settings from the environment.

    Returns:
        The complete config, or ``None`` when any required value is absent or unsafe
        (mail is then off; callers store the request and skip the notice).
    """
    username = os.environ.get("SMTP_USERNAME", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    mail_from = os.environ.get("ACCESS_REQUEST_MAIL_FROM", "").strip()
    notify_to = os.environ.get("ACCESS_REQUEST_NOTIFY_TO", "").strip()
    base_url = _clean_base_url(os.environ.get("APP_BASE_URL", "").strip())
    host = os.environ.get("SMTP_HOST", "").strip()
    if not (username and password and notify_to and base_url):
        return None
    try:
        port = int(os.environ.get("SMTP_PORT", "").strip() or _DEFAULT_PORT)
        notify_to = clean_email(notify_to)
        login_address = _login_address(username)
        if login_address is not None:
            username = login_address
        elif _LOGIN_NAME_RE.fullmatch(username) is None:
            raise ValueError("login name")
        # A sender that is set but malformed turns mail off; it never falls back to the
        # login address, which would send under an address the operator did not choose.
        sender = clean_email(mail_from) if mail_from else login_address
    except (ValueError, InvalidEmailError):
        logger.error("access-request mail settings are malformed; mail stays off")
        return None
    if sender is None:
        logger.error("access-request mail has no sender address (ACCESS_REQUEST_MAIL_FROM); mail stays off")
        return None
    if not host:
        # The Gmail default belongs to the Gmail login. With a relay login the host must be
        # stated, or a missing SMTP_HOST would offer the relay's API key to smtp.gmail.com.
        if login_address is None:
            logger.error("access-request mail has a relay login but no SMTP_HOST; mail stays off")
            return None
        host = _DEFAULT_HOST
    if not 0 < port < 65536 or any(ch.isspace() for ch in host):
        logger.error("access-request mail settings are malformed; mail stays off")
        return None
    return MailConfig(
        host=host,
        port=port,
        username=username,
        password=password,
        mail_from=sender,
        notify_to=notify_to,
        base_url=base_url,
    )


def _login_address(username: str) -> str | None:
    """The login name as a cleaned address when it is one (Gmail), else ``None`` (a relay)."""
    try:
        return clean_email(username)
    except InvalidEmailError:
        return None


def _address(addr_spec: str, display_name: str = "") -> Address:
    local, _, domain = clean_email(addr_spec).partition("@")
    return Address(display_name=display_name, username=local, domain=domain)


def _new_message(cfg: MailConfig, *, to: str, subject: str, body: str, reply_to: str = "") -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = _address(cfg.mail_from, "Shelfwright")
    msg["To"] = _address(to)
    if reply_to:
        msg["Reply-To"] = _address(reply_to)
    msg["Subject"] = subject
    # smtplib adds neither; a message without them reads as machine spam to receiving
    # filters, and the "you're in" note is the one mail a stranger's provider must accept.
    msg["Date"] = formatdate(localtime=False, usegmt=True)
    msg["Message-ID"] = make_msgid(domain=cfg.mail_from.partition("@")[2])
    msg.set_content(body)
    return msg


def build_operator_notice(
    cfg: MailConfig,
    *,
    first_name: str,
    last_name: str,
    email: str,
    approve_url: str,
    decline_url: str,
    other_pending: int,
) -> EmailMessage:
    """Build the "someone asked to join" notice for the operator inbox.

    Args:
        cfg: Mail settings.
        first_name: Requester's (validated) first name.
        last_name: Requester's (validated) last name.
        email: Requester's verified email.
        approve_url: Signed approve link.
        decline_url: Signed decline link.
        other_pending: Count of OTHER pending requests — the self-healing hint for any
            notice that was lost to a mail outage.

    Returns:
        A plain-text message addressed to the operator only, with no Reply-To: the only
        useful reply target would be the requester, and no requester-supplied value goes
        into a header (their address is in the body for the operator to copy).

    Raises:
        ValueError: A header value contains CR/LF (EmailMessage refuses to fold it).
    """
    body = (
        f"{first_name} {last_name} <{email}> asked to join Shelfwright.\n"
        "\n"
        f"Approve: {approve_url}\n"
        "\n"
        f"Decline: {decline_url}\n"
        "\n"
        "Each link opens a confirmation page; nothing changes until you confirm there.\n"
        "The links expire in 7 days. After that, or if email is down, use the CLI:\n"
        f"  librarian access approve {email}\n"
        "\n"
        f"Other requests still pending: {other_pending}  (librarian access list)\n"
        "\n"
        "Anyone with these links can decide this request - no sign-in is asked for.\n"
        "Do not forward this email.\n"
    )
    return _new_message(
        cfg, to=cfg.notify_to, subject=f"Shelfwright access request: {first_name} {last_name}", body=body
    )


def build_operator_message(cfg: MailConfig, *, subject: str, body: str) -> EmailMessage:
    """Build a plain-text message for the operator inbox (``ACCESS_REQUEST_NOTIFY_TO``).

    For the operator's own reports (the weekly style vocabulary digest, ADR-085). The body is
    built by the caller from catalog data only; nothing in it reaches a header.

    Raises:
        ValueError: ``subject`` contains CR/LF.
    """
    return _new_message(cfg, to=cfg.notify_to, subject=subject, body=body)


def build_approved_notice(cfg: MailConfig, *, to_email: str) -> EmailMessage:
    """Build the short "you're in" note for an approved requester.

    Carries no requester-supplied text at all, so approval can never relay someone's
    chosen words from the Shelfwright mailbox. Reply-To is the operator inbox: nothing
    receives mail at the sender address, and a new user's natural reply should arrive.

    Args:
        cfg: Mail settings.
        to_email: The requester's verified email.

    Returns:
        A plain-text message addressed to the requester only; replies go to the operator.

    Raises:
        ValueError: ``to_email`` is not a single plain mailbox.
    """
    body = (
        "Good news - your Shelfwright access request was approved.\n"
        "\n"
        f"Sign in with this Google account at {cfg.base_url}\n"
    )
    return _new_message(
        cfg, to=to_email, subject="You're in: Shelfwright access approved", body=body, reply_to=cfg.notify_to
    )


def _deliver(cfg: MailConfig, msg: EmailMessage, recipient: str) -> bool:
    global _in_flight, _breaker_open_until
    try:
        context = ssl.create_default_context()
        # local_hostname is given so smtplib does not call socket.getfqdn() — a reverse-DNS
        # lookup that no socket timeout covers.
        with _smtp_factory(
            cfg.host,
            cfg.port,
            local_hostname=urlsplit(cfg.base_url).hostname,
            timeout=SMTP_TIMEOUT_SECONDS,
            context=context,
        ) as smtp:
            smtp.login(cfg.username, cfg.password)
            smtp.send_message(msg, from_addr=cfg.mail_from, to_addrs=[recipient])
        return True
    except Exception as exc:  # noqa: BLE001 - mail is best-effort; the request is already stored
        # Type + SMTP code only. Neither the exception text (server banners can echo input)
        # nor the message (it contains signed links) is logged.
        code = getattr(exc, "smtp_code", None)
        logger.error(
            "access-request email failed: %s (smtp_code=%s); pausing mail for %ds",
            type(exc).__name__,
            code,
            BREAKER_SECONDS,
        )
        with _in_flight_lock:
            _breaker_open_until = time.monotonic() + BREAKER_SECONDS
        return False
    finally:
        with _in_flight_lock:
            _in_flight -= 1


def in_flight() -> int:
    """Number of sends queued or running (observability + tests)."""
    with _in_flight_lock:
        return _in_flight


def available() -> bool:
    """False while mail is paused after a failed send (see ``BREAKER_SECONDS``)."""
    with _in_flight_lock:
        return time.monotonic() >= _breaker_open_until


def reset_breaker() -> None:
    """Close the failure breaker (tests; a process restart does the same in prod)."""
    global _breaker_open_until
    with _in_flight_lock:
        _breaker_open_until = 0.0


def send_outcome(cfg: MailConfig, msg: EmailMessage, *, wait_seconds: float = SEND_WAIT_SECONDS) -> str:
    """Send ``msg`` to its single ``To`` recipient, waiting at most ``wait_seconds``.

    Args:
        cfg: Mail settings.
        msg: A message from one of the ``build_*`` functions.
        wait_seconds: Upper bound on how long the caller blocks.

    Returns:
        ``SENT`` when the SMTP server accepted the message within the wait; ``NOT_SENT``
        when it definitely did not go (failure, mail paused, backlog cap) — the caller may
        release whatever it reserved; ``UNKNOWN`` when the wait expired with the send still
        in flight (it may yet be delivered, so nothing should be released). The caller's
        own work (a stored request, a recorded decision) is never affected.
    """
    global _in_flight
    recipient = clean_email(str(msg["To"].addresses[0].addr_spec))
    if not available():
        return NOT_SENT
    with _in_flight_lock:
        if _in_flight >= MAX_IN_FLIGHT:
            logger.error("access-request email skipped: %d sends already in flight", _in_flight)
            return NOT_SENT
        _in_flight += 1
    try:
        future = _executor.submit(_deliver, cfg, msg, recipient)
    except Exception:  # noqa: BLE001 - e.g. interpreter shutdown; never fail the caller
        with _in_flight_lock:
            _in_flight -= 1
        logger.error("access-request email could not be scheduled")
        return NOT_SENT
    try:
        return SENT if future.result(timeout=wait_seconds) else NOT_SENT
    except concurrent.futures.TimeoutError:
        logger.warning("access-request email still sending after %.0fs; answering without it", wait_seconds)
        return UNKNOWN


def send_bounded(cfg: MailConfig, msg: EmailMessage, *, wait_seconds: float = SEND_WAIT_SECONDS) -> bool:
    """``send_outcome`` collapsed to "was it accepted within the wait?"."""
    return send_outcome(cfg, msg, wait_seconds=wait_seconds) == SENT
