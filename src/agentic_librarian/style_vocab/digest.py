"""The weekly style vocabulary digest (GH #72, ADR-085; spec "Digest and removal").

Owner decisions of 2026-12-13: the digest is weekly, and an accepted tag goes live at once
(readers see it and the next classify prompt offers it); the digest is how the owner learns
of it afterwards and can remove it.

One email to the operator address the app already uses for access requests
(``ACCESS_REQUEST_NOTIFY_TO``), through ``access/mailer.py``'s SMTP settings. The address is
configuration, never in the repository. The email lists, since the last digest that was
sent: each accepted tag with its field, definition, the discriminator's reason and how many
entities carry it; the aliases; the rejections; the owner's removals and re-approvals; how
often the discriminator could not decide (and why); and how many tags still wait. Every
line is catalog vocabulary: no reader, title or person appears.

Windows, so no week is lost and none is sent twice:

* A digest covers ``[the end of the last digest that was SENT, now)``; the first covers
  everything since the decisions log began. A send that fails records nothing, so the next
  run covers both weeks.
* The window is read, the email sent and the digest recorded under one transaction-scoped
  advisory lock, so two runs at once cannot both send the same window. The digest also holds
  the decision lock, and both it and every decision take their time from the DATABASE's
  clock after that lock: a decision cannot commit into a window already sent, whatever
  machine made it. Decisions wait while a digest sends (at most a minute, once a week).
* A week with no decision sends nothing and records nothing.

Residual: if the send succeeds and the process dies before the record commits (or the
SMTP answer does not come back within the wait), the next run sends that window again. A
duplicate was preferred to a lost week.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.access import mailer
from agentic_librarian.db.get_or_create import advisory_xact_lock
from agentic_librarian.db.models import StyleVocabularyDecision
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import DecisionLogEntry

DIGEST_LOCK_NAMESPACE = 85
DIGEST_LOCK_KEY = "style-vocabulary-digest"
SEND_WAIT_SECONDS = 60
SUBJECT = "Shelfwright style vocabulary: weekly digest"

SENT, NOTHING, NOT_SENT, NOT_CONFIGURED, DRY_RUN = "sent", "nothing", "not_sent", "not_configured", "dry_run"


@dataclass(frozen=True)
class DigestResult:
    """What one digest run did."""

    status: str
    start: datetime | None = None
    end: datetime | None = None
    decisions: int = 0
    body: str = ""


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _carried(entry: DecisionLogEntry) -> str:
    return f"carried by {entry.links}"


def build_body(entries: Sequence[DecisionLogEntry], waiting: int, start: datetime, end: datetime) -> str:
    """The digest's plain text."""
    accepted = [e for e in entries if e.decision == service.ACCEPT and e.previous_status == service.PROPOSED]
    reapproved = [e for e in entries if e.decision == service.ACCEPT and e.previous_status != service.PROPOSED]
    aliased = [e for e in entries if e.decision == service.ALIAS]
    rejected = [e for e in entries if e.decision == service.REJECT]
    removed = [e for e in entries if e.decision == service.REMOVE]
    deferred = [e for e in entries if e.decision == service.DEFERRED]
    lines = [f"Style vocabulary decisions from {_when(start)} to {_when(end)}.", ""]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.extend([title, *rows, ""])

    section(
        "Accepted (already visible to readers and offered to the scout):",
        [
            f"- {e.entity} {e.field}: {e.name} - {e.definition or ''} ({_carried(e)}; {e.decided_by}). Why: {e.reason}"
            for e in accepted
        ],
    )
    section(
        "Aliased (the links now carry the target):",
        [f"- {e.entity} {e.field}: {e.name} -> {e.alias_name} ({e.decided_by}). Why: {e.reason}" for e in aliased],
    )
    section(
        "Rejected (links kept, never read):",
        [f"- {e.entity} {e.field}: {e.name} ({e.decided_by}). Why: {e.reason}" for e in rejected],
    )
    section(
        "Removed by the owner:",
        [
            f"- {e.entity} {e.field}: {e.name}" + (f" -> {e.alias_name}" if e.alias_name else "") + f". Why: {e.reason}"
            for e in removed
        ],
    )
    section(
        "Re-approved by the owner:",
        [f"- {e.entity} {e.field}: {e.name} ({_carried(e)}). Why: {e.reason}" for e in reapproved],
    )
    if deferred:
        reasons = Counter(e.reason.split(":", 1)[0] for e in deferred)
        tags = len({e.vocabulary_id for e in deferred})
        lines.append(f"Not decided ({len(deferred)} attempt(s) on {tags} tag(s); they stay proposed and are retried):")
        lines.extend(f"- {reason}: {count}" for reason, count in reasons.most_common())
        lines.append("")
    lines.append(f"Still waiting for a decision: {waiting} proposed tag(s).")
    lines.extend(
        [
            "",
            '"Carried by" counts the works, authors, narrators and recordings that hold the tag (for an alias,',
            "the target). To remove an accepted tag (its links are kept; re-approving undoes it):",
            '  python scripts/style_vocabulary.py remove --scope book --field <field> --name "<tag>" --reason "..."',
            "  (add --alias-to <tag> to move its links to an approved tag of the same field)",
            "Runbook: docs/runbooks/style-rescout.md, section 9.",
        ]
    )
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class DigestSource:
    """One vocabulary's digest: its locks, its decisions log, its text and its record.

    The window, lock and send rules (module docstring) are ``run_window_digest``'s and are
    the same for every vocabulary; this says where its rows live (style: here; tropes:
    ``trope_vocab/digest.py``, ADR-088).

    Attributes:
        lock_namespace: Advisory-lock class of the digest lock.
        lock_key: Key of the digest lock.
        subject: The email's subject.
        lock_decisions: Takes the vocabulary's decision lock and returns the database clock.
        latest_end: The end of the last digest that was sent, or None.
        first_decision: The earliest logged decision time, or None.
        entries: The logged decisions in ``[start, end)``.
        waiting: How many proposals still wait.
        build_body: The email's text from (entries, waiting, start, end).
        record: Records a sent digest (session, start, end, decisions, now).
    """

    lock_namespace: int
    lock_key: str
    subject: str
    lock_decisions: Callable[[Session], datetime]
    latest_end: Callable[[Session], datetime | None]
    first_decision: Callable[[Session], datetime | None]
    entries: Callable[[Session, datetime, datetime], Sequence]
    waiting: Callable[[Session], int]
    build_body: Callable[[Sequence, int, datetime, datetime], str]
    record: Callable[[Session, datetime, datetime, int, datetime], None]


def run_window_digest(
    db_manager: DatabaseManager,
    source: DigestSource,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    config: mailer.MailConfig | None = None,
    send: Callable[..., str] = mailer.send_outcome,
) -> DigestResult:
    """Send ``source``'s digest of the decisions since the last one that was sent.

    Args:
        db_manager: The database.
        source: Which vocabulary.
        now: The end of the window; defaults to now.
        dry_run: Build and return the body; send and record nothing.
        config: Mail settings; read from the environment when omitted.
        send: The sender (``mailer.send_outcome``); injectable for tests.

    Returns:
        ``sent``, ``nothing`` (no decision in the window), ``not_sent`` (the send failed: the
        window stays open), ``not_configured`` (mail settings missing) or ``dry_run``.
    """
    with db_manager.get_session() as session:
        advisory_xact_lock(session, source.lock_namespace, source.lock_key)
        # The decision lock too: no decision is half-committed while the window is read, and
        # one made later takes a later database time (service.lock_decisions).
        clock = source.lock_decisions(session)
        now = now or clock
        start = source.latest_end(session)
        if start is None:
            start = source.first_decision(session)
        if start is None or start >= now:
            return DigestResult(NOTHING, start, now)
        entries = source.entries(session, start, now)
        if not entries:
            return DigestResult(NOTHING, start, now)
        waiting = source.waiting(session)
        body = source.build_body(entries, waiting, start, now)
        if dry_run:
            return DigestResult(DRY_RUN, start, now, len(entries), body)
        config = config or mailer.load_mail_config()
        if config is None:
            return DigestResult(NOT_CONFIGURED, start, now, len(entries), body)
        message = mailer.build_operator_message(config, subject=source.subject, body=body)
        outcome = send(config, message, wait_seconds=SEND_WAIT_SECONDS)
        if outcome != mailer.SENT:
            # Nothing recorded: the next run covers this window too.
            return DigestResult(NOT_SENT, start, now, len(entries), body)
        source.record(session, start, now, len(entries), now)
    return DigestResult(SENT, start, now, len(entries), body)


def _first_style_decision(session: Session) -> datetime | None:
    return session.execute(select(func.min(StyleVocabularyDecision.decided_at))).scalar_one_or_none()


STYLE_SOURCE = DigestSource(
    lock_namespace=DIGEST_LOCK_NAMESPACE,
    lock_key=DIGEST_LOCK_KEY,
    subject=SUBJECT,
    lock_decisions=service.lock_decisions,
    latest_end=service.latest_digest_end,
    first_decision=_first_style_decision,
    entries=service.decisions_between,
    waiting=lambda session: len(service.list_proposed(session)),
    build_body=lambda entries, waiting, start, end: build_body(entries, waiting, start, end),
    record=lambda session, start, end, decisions, now: service.record_digest(session, start, end, decisions, now=now),
)


def run_digest(
    db_manager: DatabaseManager,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    config: mailer.MailConfig | None = None,
    send: Callable[..., str] = mailer.send_outcome,
) -> DigestResult:
    """Send the style digest of the decisions since the last one that was sent
    (``run_window_digest`` with the style vocabulary)."""
    return run_window_digest(db_manager, STYLE_SOURCE, now=now, dry_run=dry_run, config=config, send=send)


def report(result: DigestResult, *, dry_run: bool) -> int:
    """Print a digest run's outcome: 0 when sent or nothing to send (or a dry run), 1 otherwise."""
    if result.body and dry_run:
        print(result.body)
    window = f"{_when(result.start)} to {_when(result.end)}" if result.start and result.end else "no decisions yet"
    print(f"digest: {result.status} ({result.decisions} decision(s), {window})")
    return 0 if result.status in (SENT, NOTHING, DRY_RUN) else 1


def main(db_manager: DatabaseManager, *, dry_run: bool = False) -> int:
    """The digest job: 0 when sent or nothing to send (or a dry run), 1 otherwise."""
    return report(run_digest(db_manager, dry_run=dry_run), dry_run=dry_run)
