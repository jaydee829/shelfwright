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


def run_digest(
    db_manager: DatabaseManager,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    config: mailer.MailConfig | None = None,
    send: Callable[..., str] = mailer.send_outcome,
) -> DigestResult:
    """Send the digest of the decisions since the last one that was sent.

    Args:
        db_manager: The database.
        now: The end of the window; defaults to now.
        dry_run: Build and return the body; send and record nothing.
        config: Mail settings; read from the environment when omitted.
        send: The sender (``mailer.send_outcome``); injectable for tests.

    Returns:
        ``sent``, ``nothing`` (no decision in the window), ``not_sent`` (the send failed: the
        window stays open), ``not_configured`` (mail settings missing) or ``dry_run``.
    """
    with db_manager.get_session() as session:
        advisory_xact_lock(session, DIGEST_LOCK_NAMESPACE, DIGEST_LOCK_KEY)
        # The decision lock too: no decision is half-committed while the window is read, and
        # one made later takes a later database time (service.lock_decisions).
        clock = service.lock_decisions(session)
        now = now or clock
        start = service.latest_digest_end(session)
        if start is None:
            start = session.execute(select(func.min(StyleVocabularyDecision.decided_at))).scalar_one_or_none()
        if start is None or start >= now:
            return DigestResult(NOTHING, start, now)
        entries = service.decisions_between(session, start, now)
        if not entries:
            return DigestResult(NOTHING, start, now)
        waiting = len(service.list_proposed(session))
        body = build_body(entries, waiting, start, now)
        if dry_run:
            return DigestResult(DRY_RUN, start, now, len(entries), body)
        config = config or mailer.load_mail_config()
        if config is None:
            return DigestResult(NOT_CONFIGURED, start, now, len(entries), body)
        message = mailer.build_operator_message(config, subject=SUBJECT, body=body)
        outcome = send(config, message, wait_seconds=SEND_WAIT_SECONDS)
        if outcome != mailer.SENT:
            # Nothing recorded: the next run covers this window too.
            return DigestResult(NOT_SENT, start, now, len(entries), body)
        service.record_digest(session, start, now, len(entries), now=now)
    return DigestResult(SENT, start, now, len(entries), body)


def main(db_manager: DatabaseManager, *, dry_run: bool = False) -> int:
    """The digest job: 0 when sent or nothing to send (or a dry run), 1 otherwise."""
    result = run_digest(db_manager, dry_run=dry_run)
    if result.body and dry_run:
        print(result.body)
    window = f"{_when(result.start)} to {_when(result.end)}" if result.start and result.end else "no decisions yet"
    print(f"digest: {result.status} ({result.decisions} decision(s), {window})")
    return 0 if result.status in (SENT, NOTHING, DRY_RUN) else 1
