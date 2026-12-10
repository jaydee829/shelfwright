"""Shared fakes for the access-request tests (GH #165): a recording SMTP stand-in and the
environment a fully configured deployment would have. No test ever opens a real SMTP
connection — test/conftest.py additionally makes the real factory unreachable."""

from __future__ import annotations

import re
import threading

SIGNING_SECRET = "unit-test-signing-secret-0123456789abcdef"
# The deployed shape: a relay (Resend) whose login name is not an address, so the sender is
# its own setting. Every key here is required in this shape — removing any one turns mail off.
MAIL_ENV = {
    "SMTP_HOST": "smtp.resend.com",
    "SMTP_USERNAME": "resend",
    "SMTP_PASSWORD": "app-password-123456",
    "ACCESS_REQUEST_MAIL_FROM": "access@shelfwright.app",
    "ACCESS_REQUEST_NOTIFY_TO": "operator@example.com",
    "APP_BASE_URL": "https://shelfwright.app",
}
# The documented alternative: Gmail with an app password. The login name IS the sender and
# the host/port defaults apply, so neither ACCESS_REQUEST_MAIL_FROM nor SMTP_HOST is set.
GMAIL_ENV = {
    "SMTP_USERNAME": "shelfwright.app@gmail.com",
    "SMTP_PASSWORD": "app-password-123456",
    "ACCESS_REQUEST_NOTIFY_TO": "operator@example.com",
    "APP_BASE_URL": "https://shelfwright.app",
}
_OPTIONAL = ("SMTP_PORT", "ACCESS_REQUEST_DAILY_EMAIL_CAP")


class FakeSMTP:
    """Records the SMTP conversation instead of opening a socket."""

    instances: list[FakeSMTP] = []
    fail_with: Exception | None = None
    block: threading.Event | None = None

    def __init__(self, host, port, local_hostname=None, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.local_hostname = local_hostname
        self.logins: list[tuple[str, str]] = []
        self.sent: list[tuple[object, str, list[str]]] = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, username, password):
        if FakeSMTP.block is not None:
            FakeSMTP.block.wait(5)
        if FakeSMTP.fail_with is not None:
            raise FakeSMTP.fail_with
        self.logins.append((username, password))

    def send_message(self, msg, from_addr=None, to_addrs=None):
        self.sent.append((msg, from_addr, list(to_addrs)))

    @classmethod
    def reset(cls) -> None:
        cls.instances = []
        cls.fail_with = None
        cls.block = None

    @classmethod
    def outbox(cls) -> list[tuple[object, str, list[str]]]:
        """Every (message, envelope-from, envelope-to) accepted so far, in order."""
        return [item for smtp in cls.instances for item in smtp.sent]


def clear_access_env(monkeypatch) -> None:
    """Start from 'nothing configured' regardless of the developer's shell or .env."""
    for key in (*MAIL_ENV, *_OPTIONAL, "ACCESS_REQUEST_SIGNING_SECRET"):
        monkeypatch.delenv(key, raising=False)


def configure_access_env(monkeypatch, *, mail: bool = True, signing: bool = True) -> None:
    """Set the env a configured deployment has (mail and/or signing)."""
    clear_access_env(monkeypatch)
    if mail:
        for key, value in MAIL_ENV.items():
            monkeypatch.setenv(key, value)
    if signing:
        monkeypatch.setenv("ACCESS_REQUEST_SIGNING_SECRET", SIGNING_SECRET)


def decision_links(msg) -> dict[str, str]:
    """Pull the Approve/Decline URLs out of an operator notice exactly as the operator
    would see them in the mail body."""
    body = msg.get_content()
    return {
        label.lower(): re.search(rf"^{label}: (\S+)$", body, re.MULTILINE).group(1) for label in ("Approve", "Decline")
    }
