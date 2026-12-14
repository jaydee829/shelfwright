"""The weekly trope digest (GH #204, ADR-088): what the trope discriminator and the owner
decided since the last digest that was sent.

The window, lock and send rules are the style digest's, through the shared engine
(``style_vocab.digest.run_window_digest``): a digest covers ``[the end of the last one SENT,
now)``, a failed send records nothing, a week with no decision sends nothing, and the digest
holds the trope decision lock while it reads, sends and records. Its own email (subject
``SUBJECT``) and its own record table (``trope_digests``), so the style digest is unchanged.

Every line is catalog vocabulary: no reader, title or person appears.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime

from agentic_librarian.access import mailer
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab.digest import DigestResult, DigestSource, _when, report, run_window_digest
from agentic_librarian.trope_vocab import service
from agentic_librarian.trope_vocab.service import DecisionLogEntry

DIGEST_LOCK_NAMESPACE = service.DECISION_LOCK_NAMESPACE
DIGEST_LOCK_KEY = "trope-digest"
SUBJECT = "Shelfwright tropes: weekly digest"


def build_body(entries: Sequence[DecisionLogEntry], waiting: int, start: datetime, end: datetime) -> str:
    """The digest's plain text."""
    accepted = [e for e in entries if e.decision == service.ACCEPT and e.previous_status == service.PROPOSED]
    reapproved = [e for e in entries if e.decision == service.ACCEPT and e.previous_status != service.PROPOSED]
    aliased = [e for e in entries if e.decision == service.ALIAS]
    rejected = [e for e in entries if e.decision == service.REJECT]
    removed = [e for e in entries if e.decision == service.REMOVE]
    deferred = [e for e in entries if e.decision == service.DEFERRED]
    lines = [f"Trope decisions from {_when(start)} to {_when(end)}.", ""]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.extend([title, *rows, ""])

    section(
        "Accepted (already visible to readers and used in matching):",
        [
            f"- {e.name}"
            + (f" - {e.definition}" if e.definition else "")
            + f" (on {e.links} work(s); {e.decided_by}). Why: {e.reason}"
            for e in accepted
        ],
    )
    section(
        "Aliased (the links now carry the target):",
        [f"- {e.name} -> {e.alias_name} (on {e.links} work(s); {e.decided_by}). Why: {e.reason}" for e in aliased],
    )
    section(
        "Rejected (links kept, never read):",
        [f"- {e.name} ({e.decided_by}). Why: {e.reason}" for e in rejected],
    )
    section(
        "Removed by the owner:",
        [f"- {e.name}" + (f" -> {e.alias_name}" if e.alias_name else "") + f". Why: {e.reason}" for e in removed],
    )
    section(
        "Re-approved by the owner:",
        [f"- {e.name} (on {e.links} work(s)). Why: {e.reason}" for e in reapproved],
    )
    if deferred:
        reasons = Counter(e.reason.split(":", 1)[0] for e in deferred)
        tropes = len({e.trope_id for e in deferred})
        lines.append(
            f"Not decided ({len(deferred)} attempt(s) on {tropes} trope(s); they stay proposed and are retried):"
        )
        lines.extend(f"- {reason}: {count}" for reason, count in reasons.most_common())
        lines.append("")
    lines.append(f"Still waiting for a decision: {waiting} proposed trope(s).")
    lines.extend(
        [
            "",
            "To remove an accepted trope (its links are kept; re-approving undoes it):",
            '  python scripts/trope_vocabulary.py remove --name "<trope>" --reason "..."',
            "  (add --alias-to <trope> to move its links to another approved trope)",
            "Runbook: docs/runbooks/trope-vocabulary.md.",
        ]
    )
    return "\n".join(lines) + "\n"


SOURCE = DigestSource(
    lock_namespace=DIGEST_LOCK_NAMESPACE,
    lock_key=DIGEST_LOCK_KEY,
    subject=SUBJECT,
    lock_decisions=service.lock_decisions,
    latest_end=service.latest_digest_end,
    first_decision=service.first_decision,
    entries=service.decisions_between,
    waiting=lambda session: len(service.list_proposed(session)),
    build_body=build_body,
    record=service.record_digest,
)


def run_digest(
    db_manager: DatabaseManager,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    config: mailer.MailConfig | None = None,
    send: Callable[..., str] = mailer.send_outcome,
) -> DigestResult:
    """Send the trope digest of the decisions since the last one that was sent."""
    return run_window_digest(db_manager, SOURCE, now=now, dry_run=dry_run, config=config, send=send)


def main(db_manager: DatabaseManager, *, dry_run: bool = False) -> int:
    """The digest job: 0 when sent or nothing to send (or a dry run), 1 otherwise."""
    return report(run_digest(db_manager, dry_run=dry_run), dry_run=dry_run)
