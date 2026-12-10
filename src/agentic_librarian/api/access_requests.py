"""Request-access routes (GH #165, ADR-065).

Two audiences, two kinds of authority:

* ``GET/POST /api/access-request`` — the signed-in stranger. Authority is a verified
  Firebase identity (no users row needed); every read and write is keyed on the token's
  own email, so the routes cannot be used to look at or touch anyone else's request.
* ``GET/POST /api/access-request/decision`` — the operator, tapping an emailed link on a
  phone with no session at all. Authority is the signed token and ONLY the token: the
  request id and the action are read from inside it, never from a parameter beside it.
  GET never mutates (mail scanners follow links); the POST from the confirm page does.

These are the only /api routes without ``get_current_user``. They live under /api anyway
so they can never collide with an SPA client route (#151).
"""

from __future__ import annotations

import asyncio
import html
import logging
import os
import secrets
from datetime import datetime
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from agentic_librarian.access import mailer, service, tokens
from agentic_librarian.access.names import InvalidNameError, clean_name
from agentic_librarian.api import auth
from agentic_librarian.api.auth import VerifiedIdentity, get_verified_identity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/access-request")

DECISION_PATH = "/api/access-request/decision"
_MAX_FORM_BYTES = 2048
_UNAVAILABLE_DETAIL = "Access requests are not available yet."


def _signing_secret() -> str | None:
    return os.environ.get("ACCESS_REQUEST_SIGNING_SECRET")


def _identity(user: VerifiedIdentity) -> service.Identity:
    return service.Identity(uid=user.uid, email=user.email)


# ---------------------------------------------------------------------------------------
# Requester: status + submit
# ---------------------------------------------------------------------------------------


class AccessRequestIn(BaseModel):
    """Submitted names. The email is never accepted from the body — it is the verified
    address inside the caller's ID token."""

    first_name: str
    last_name: str


@router.get("")
def get_access_request(user: VerifiedIdentity = Depends(get_verified_identity)) -> dict:  # noqa: B008
    """The caller's own request state: ``none`` | ``pending`` | ``approved`` — and nothing
    else. No names or dates are echoed: a declined request must read exactly like a
    pending one, and any stored field a re-submit can change would tell them apart.

    Side effect (requester's own request only): if the operator was never emailed about a
    pending request — mail was off, capped, or failed when it was stored — this is where it
    gets its notice, because the "request received" page has no form to re-submit."""
    identity = _identity(user)
    try:
        view = service.get_status(auth.db_manager, identity)
        if view.unnotified:
            cfg, secret = mailer.load_mail_config(), _signing_secret()
            if cfg is not None and _can_notify(cfg, secret):
                notice = service.claim_unnotified(auth.db_manager, identity)
                if notice is not None:
                    _notify_operator(notice, cfg, secret)
    except service.AccessRequestsUnavailableError:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE_DETAIL) from None
    return {"status": view.status}


def _decision_url(cfg: mailer.MailConfig, token: str) -> str:
    return f"{cfg.base_url}{DECISION_PATH}?t={token}"


def _notify_operator(notice: service.NoticeJob, cfg: mailer.MailConfig, secret: str | None) -> None:
    """Email the operator. Best-effort by contract: the request is already committed, so
    nothing here may raise into the submit response."""
    try:
        approve = tokens.sign(notice.request_id, "approve", secret=secret)
        decline = tokens.sign(notice.request_id, "decline", secret=secret)
        msg = mailer.build_operator_notice(
            cfg,
            first_name=notice.first_name,
            last_name=notice.last_name,
            email=notice.email,
            approve_url=_decision_url(cfg, approve),
            decline_url=_decision_url(cfg, decline),
            other_pending=notice.other_pending,
        )
        outcome = mailer.send_outcome(cfg, msg)
    except Exception as exc:  # noqa: BLE001
        logger.error("access-request notice could not be built/sent: %s", type(exc).__name__)
        outcome = mailer.NOT_SENT
    if outcome == mailer.NOT_SENT:
        # Definitely not delivered: give the slot back so the requester's next status
        # check retries (mail pauses itself after a failure, so this cannot be looped).
        # UNKNOWN keeps the slot — the message may still arrive, and a duplicate notice
        # per page load would be worse than a rare missed one.
        try:
            service.release_notice(auth.db_manager, notice)
        except Exception as exc:  # noqa: BLE001
            logger.error("access-request notice slot could not be released: %s", type(exc).__name__)
    logger.info("access request %s stored; operator notice outcome=%s", notice.request_id, outcome)


def _can_notify(cfg: mailer.MailConfig | None, secret: str | None) -> bool:
    """Configured AND not paused. While paused no slot is claimed at all, so nothing
    needs releasing and nothing counts toward the daily cap."""
    return cfg is not None and tokens.is_configured(secret) and mailer.available()


@router.post("")
def submit_access_request(
    body: AccessRequestIn,
    user: VerifiedIdentity = Depends(get_verified_identity),  # noqa: B008
) -> dict:
    """Store the caller's request to join and (when mail is configured, outside the
    cooldown, and under the daily cap) email the operator. Storing never depends on mail."""
    try:
        first_name = clean_name(body.first_name)
        last_name = clean_name(body.last_name)
    except InvalidNameError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    cfg = mailer.load_mail_config()
    secret = _signing_secret()
    notify = _can_notify(cfg, secret)
    try:
        result = service.submit(auth.db_manager, _identity(user), first_name, last_name, notify=notify)
    except service.AccessRequestsUnavailableError:
        raise HTTPException(status_code=503, detail=_UNAVAILABLE_DETAIL) from None
    if result.notice is not None and cfg is not None:
        _notify_operator(result.notice, cfg, secret)
    elif result.status == service.PENDING and not notify:
        logger.warning("access request stored without a notice (mail/signing unconfigured or paused)")
    return {"status": result.status}


# ---------------------------------------------------------------------------------------
# Operator: decision pages
# ---------------------------------------------------------------------------------------

# Self-contained page: the operator is not signed in and the SPA bundle is not loaded, so
# the app's tokens (index.css) are mirrored here by hand. No scripts, no external
# requests — the CSP below forbids both.
_PAGE_CSS = """
:root{--bg:#f3e8d2;--surface:#f9efd9;--text:#241f1a;--muted:#5a4f43;--border:#e6d4ad;
--accent:#9a3b2e;--on-accent:#fff3ec;--gilt:#c79a3e;--danger:#b23a2b;--ok:#3f7d4f;
--shadow:0 10px 22px -16px rgba(80,50,20,.5)}
@media (prefers-color-scheme:dark){:root{--bg:#14121d;--surface:#1d1a28;--text:#f4ecda;
--muted:#bcb2a3;--border:#4a3f5e;--accent:#e3b85e;--on-accent:#1a160f;--gilt:#e3b85e;
--danger:#f08a7e;--ok:#79c089;--shadow:0 12px 30px -18px rgba(0,0,0,.8)}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;
background:var(--bg);color:var(--text);
font-family:'Inter Variable',Inter,system-ui,-apple-system,'Segoe UI',sans-serif;line-height:1.6}
.card{background:var(--surface);border:1px solid var(--border);border-radius:14px;
padding:32px;max-width:440px;width:100%;text-align:center;box-shadow:var(--shadow)}
h1{font-family:'Literata Variable',Literata,Georgia,serif;font-weight:600;font-size:1.6rem;
line-height:1.25;margin:0 0 16px}
.gilt{color:var(--gilt)}
p{margin:0 0 16px;color:var(--muted)}
p:last-child{margin-bottom:0}
.who{margin:0 0 24px;padding:16px;border:1px solid var(--border);border-radius:7px;
background:color-mix(in srgb,var(--bg) 55%,var(--surface))}
.who strong{display:block;color:var(--text);font-size:1.125rem;font-weight:600;overflow-wrap:anywhere}
.who span{color:var(--muted);font-size:.875rem;overflow-wrap:anywhere}
form{margin:0 0 16px}
button{font:600 1rem/1 'Inter Variable',Inter,system-ui,sans-serif;padding:14px 24px;
min-height:48px;width:100%;border:none;border-radius:7px;cursor:pointer;
background:var(--accent);color:var(--on-accent);
box-shadow:0 0 0 1px color-mix(in srgb,var(--gilt) 45%,transparent)}
button.danger{background:var(--danger);box-shadow:none}
button:focus-visible{outline:2px solid var(--gilt);outline-offset:2px}
.ok{color:var(--ok)}.bad{color:var(--danger)}
.fine{font-size:.875rem}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.8125rem;
color:var(--text);overflow-wrap:anywhere}
"""


def _page(title: str, body_html: str, status_code: int = 200) -> HTMLResponse:
    """Wrap pre-escaped body markup in the standalone decision-page shell."""
    nonce = secrets.token_urlsafe(16)
    doc = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex, nofollow">'
        '<meta name="color-scheme" content="light dark">'
        f"<title>{html.escape(title)} · Shelfwright</title>"
        f'<style nonce="{nonce}">{_PAGE_CSS}</style></head>'
        f'<body><main class="card">{body_html}</main></body></html>'
    )
    return HTMLResponse(
        doc,
        status_code=status_code,
        headers={
            # The URL holds a bearer token: never cache it, never leak it in a Referer,
            # never let the page be framed (clickjacking the confirm button) or indexed.
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "X-Robots-Tag": "noindex, nofollow",
            "Content-Security-Policy": (
                f"default-src 'none'; style-src 'nonce-{nonce}'; form-action 'self'; "
                "base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


def _heading(text: str) -> str:
    return f'<h1><span class="gilt" aria-hidden="true">✦</span> {html.escape(text)}</h1>'


def _who(request: service.RequestView) -> str:
    name = html.escape(f"{request.first_name} {request.last_name}")
    return f'<div class="who"><strong>{name}</strong><span>{html.escape(request.email)}</span></div>'


def _message_page(title: str, paragraphs: list[str], status_code: int) -> HTMLResponse:
    body = _heading(title) + "".join(f"<p>{p}</p>" for p in paragraphs)
    return _page(title, body, status_code)


_CLI_HINT = "You can still decide from the CLI: <code>librarian access list</code>"


def _token_error_page(exc: Exception) -> HTMLResponse:
    if isinstance(exc, tokens.SigningNotConfiguredError):
        return _message_page(
            "Links are switched off",
            ["Decision links are not configured on this server, so this link cannot be used.", _CLI_HINT],
            503,
        )
    if isinstance(exc, tokens.ExpiredTokenError):
        return _message_page("This link has expired", ["Decision links are valid for 7 days.", _CLI_HINT], 410)
    return _message_page(
        "This link isn't valid",
        ["It may have been cut off or altered. Open it again from the original email.", _CLI_HINT],
        400,
    )


def _unavailable_page() -> HTMLResponse:
    return _message_page(
        "Not available yet",
        ["Access requests are not set up on this server yet (the database migration has not been run)."],
        503,
    )


def _when(moment: datetime | None) -> str:
    return f" on {moment:%d %b %Y}" if moment else ""


def _already_page(request: service.RequestView) -> HTMLResponse:
    approved = request.status == service.APPROVED
    word = "approved" if approved else "declined"
    paragraphs = [f"This request was already <strong>{word}</strong>{html.escape(_when(request.decided_at))}."]
    if not approved:
        paragraphs.append(
            "Nothing was changed. To let them in after all: "
            f"<code>librarian user invite {html.escape(request.email)}</code>"
        )
    else:
        paragraphs.append("Nothing was changed.")
    body = _heading(f"Already {word}") + _who(request) + "".join(f"<p>{p}</p>" for p in paragraphs)
    return _page(f"Already {word}", body, 200)


def _not_found_page() -> HTMLResponse:
    return _message_page("Request not found", ["This access request no longer exists."], 404)


def _verify(token: str) -> tokens.Decision | HTMLResponse:
    try:
        return tokens.verify(token, secret=_signing_secret())
    except (tokens.SigningNotConfiguredError, tokens.InvalidTokenError) as exc:
        if token:
            # Fingerprint only — the token itself is a bearer credential.
            logger.info("decision link rejected (%s) fp=%s", type(exc).__name__, tokens.fingerprint(token))
        return _token_error_page(exc)


@router.get("/decision")
def decision_page(t: str = "") -> HTMLResponse:
    """Render the confirm page for a decision link. READ-ONLY: link prefetchers and mail
    scanners issue GETs, so a GET must never decide anything."""
    decision = _verify(t)
    if isinstance(decision, HTMLResponse):
        return decision
    try:
        request = service.get_request(auth.db_manager, decision.request_id)
    except service.AccessRequestsUnavailableError:
        return _unavailable_page()
    if request is None:
        return _not_found_page()
    if request.status != service.PENDING:
        return _already_page(request)
    approve = decision.action == "approve"
    title = "Approve this request?" if approve else "Decline this request?"
    explain = (
        "Approving creates their Shelfwright account and emails them that they can sign in."
        if approve
        else "Declining is silent: they are not told, and keep seeing “request received”."
    )
    button_class = "" if approve else ' class="danger"'
    label = "Approve access" if approve else "Decline request"
    body = (
        _heading(title)
        + _who(request)
        + f'<form method="post" action="{DECISION_PATH}">'
        + f'<input type="hidden" name="t" value="{html.escape(t, quote=True)}">'
        + f'<button type="submit"{button_class}>{label}</button></form>'
        + f'<p class="fine">{explain}</p>'
        # The owner assumed this page was sign-in gated. It is not, and must say so.
        + '<p class="fine">This page does not ask you to sign in: the link itself is the key. '
        "Anyone who has it can do this, so don’t forward the email.</p>"
    )
    return _page(title, body, 200)


async def _read_form_token(request: Request) -> str:
    """Pull ``t`` out of a small urlencoded body. Hand-parsed (no python-multipart in the
    prod image) and size-capped before any work is done."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > _MAX_FORM_BYTES:
        return ""
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > _MAX_FORM_BYTES:
            return ""
    try:
        values = parse_qs(raw.decode("ascii"), keep_blank_values=False, max_num_fields=8)
    except (UnicodeDecodeError, ValueError):
        return ""
    candidates = values.get("t", [])
    return candidates[0] if len(candidates) == 1 else ""


def _apply_decision(decision: tokens.Decision) -> HTMLResponse:
    """Sync body of the confirm POST: decide, then (after the session has closed) tell an
    approved requester."""
    try:
        result = service.decide(auth.db_manager, decision.request_id, decision.action, via="link")
    except service.AccessRequestsUnavailableError:
        return _unavailable_page()
    request = result.request
    if result.outcome == "not_found" or request is None:
        return _not_found_page()
    if result.outcome == "conflict":
        body = (
            _heading("Couldn't approve")
            + _who(request)
            + "<p>An account with this email or Google sign-in already exists and belongs to a different "
            "sign-in, so no account was created and the request is still pending.</p>"
            '<p class="fine">See “Account recovery” in the rollout runbook.</p>'
        )
        return _page("Couldn't approve", body, 409)
    if not result.changed:
        return _already_page(request)
    logger.info("access request %s %s via link", request.id, result.outcome)
    if result.outcome == service.DECLINED:
        body = (
            _heading("Declined")
            + _who(request)
            + '<p><span class="bad">Request declined.</span> They were not notified.</p>'
            + f'<p class="fine">Changed your mind? <code>librarian user invite {html.escape(request.email)}</code></p>'
        )
        return _page("Declined", body, 200)
    emailed = _notify_requester(request.email)
    note = (
        "We emailed them to say they can sign in."
        if emailed
        else "The confirmation email may not have been sent — let them know they can sign in now."
    )
    body = _heading("Approved") + _who(request) + f'<p><span class="ok">Account created.</span> {html.escape(note)}</p>'
    return _page("Approved", body, 200)


def _notify_requester(email: str) -> bool:
    """Send the "you're in" note. Best-effort; returns whether it was accepted."""
    cfg = mailer.load_mail_config()
    if cfg is None:
        return False
    try:
        return mailer.send_bounded(cfg, mailer.build_approved_notice(cfg, to_email=email))
    except Exception as exc:  # noqa: BLE001 - the approval is already committed
        logger.error("approval email could not be built/sent: %s", type(exc).__name__)
        return False


@router.post("/decision")
async def decide_request(request: Request) -> HTMLResponse:
    """Perform the decision named by the token in the form body.

    The token is the whole instruction. Query-string parameters and any other form field
    are ignored, so a forged or cross-site POST cannot redirect a genuine token at a
    different request or a different action — and without a genuine token there is no
    ambient credential (no cookie, no session) for it to ride on.
    """
    token = await _read_form_token(request)
    decision = _verify(token)
    if isinstance(decision, HTMLResponse):
        return decision
    return await asyncio.to_thread(_apply_decision, decision)
