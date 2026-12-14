"""The weekly digest's text (GH #72, ADR-085), without a database. Its windows, the send and
the record are executed in test/integration/test_style_vocabulary_decisions_db.py."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from agentic_librarian.access import mailer
from agentic_librarian.style_vocab import digest, service
from agentic_librarian.style_vocab.service import DecisionLogEntry

START = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
END = START + timedelta(days=7)


def _entry(name, decision, previous="proposed", *, alias=None, definition=None, reason="A reason.", links=3):
    return DecisionLogEntry(
        uuid4(),
        uuid4(),
        "book",
        "tone",
        name,
        decision,
        "owner" if decision in (service.REMOVE,) or previous == "rejected" else "discriminator",
        START + timedelta(days=1),
        reason,
        previous,
        alias,
        definition,
        links,
        None,
    )


def test_each_kind_of_decision_has_its_own_section_and_reapprovals_are_not_called_accepts():
    entries = [
        _entry("Cozy", service.ACCEPT, definition="Comfortable and safe."),
        _entry("Emotional Intense", service.ALIAS, alias="Emotionally Intense"),
        _entry("Atmospheric", service.REJECT, reason="A tone tag."),
        _entry("Gritty", service.REMOVE, "approved", alias="Grim"),
        _entry("Gritty", service.ACCEPT, "rejected"),
        _entry("Spooky", service.DEFERRED, reason="no search query contained the term: x"),
        _entry("Spooky", service.DEFERRED, reason="no search query contained the term: y"),
    ]
    body = digest.build_body(entries, waiting=4, start=START, end=END)

    accepted = body.split("Accepted")[1].split("\n\n")[0]
    assert "- book tone: Cozy - Comfortable and safe. (carried by 3; discriminator). Why: A reason." in accepted
    assert "Gritty" not in accepted
    assert "- book tone: Emotional Intense -> Emotionally Intense (discriminator)." in body
    assert "- book tone: Atmospheric (discriminator). Why: A tone tag." in body
    assert "- book tone: Gritty -> Grim. Why: A reason." in body.split("Removed by the owner:")[1]
    assert "- book tone: Gritty (carried by 3)." in body.split("Re-approved by the owner:")[1]
    assert "Not decided (2 attempt(s) on 2 tag(s)" in body
    assert "- no search query contained the term: 2" in body
    assert "Still waiting for a decision: 4 proposed tag(s)." in body
    assert "2026-12-07 16:00 UTC to 2026-12-14 16:00 UTC" in body


def test_the_message_goes_to_the_operator_address_from_the_settings_only():
    config = mailer.MailConfig(
        host="smtp.example.invalid",
        port=465,
        username="relay",
        password="not-a-secret",
        mail_from="sender@example.invalid",
        notify_to="operator@example.invalid",
        base_url="https://example.invalid",
    )
    message = mailer.build_operator_message(config, subject=digest.SUBJECT, body="text\n")
    assert [a.addr_spec for a in message["To"].addresses] == ["operator@example.invalid"]
    assert message["Subject"] == digest.SUBJECT and message["Reply-To"] is None
