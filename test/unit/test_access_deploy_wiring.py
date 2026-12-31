"""deploy.yml ↔ code contract for the request-access settings (GH #165).

Two failure modes this pins, neither of which any runtime test can see:
* a secret referenced unconditionally in --set-secrets breaks EVERY deploy until the
  operator has created it;
* an env var name that drifts between the workflow and the code silently turns the
  feature off in prod (it fails closed, so nothing would look broken).
"""

import re
from pathlib import Path

import yaml

from agentic_librarian.access import mailer
from test.access_fakes import SIGNING_SECRET, clear_access_env

DEPLOY = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "deploy.yml"


def _flags() -> str:
    workflow = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["deploy"]["steps"]
    (deploy,) = [s for s in steps if s.get("id") == "deploy"]
    return deploy["with"]["flags"]


def _flag(name: str) -> str:
    # Split on the flag boundary, not whitespace: `${{ … }}` expressions contain spaces
    # in the workflow source (GitHub evaluates them away before gcloud sees the string).
    (value,) = [part[len(name) + 1 :].strip() for part in _flags().split("--") if part.startswith(f"{name}=")]
    return value


# An opt-in block, `${{ vars.X == 'enabled' && ... || '' }}` at the end of a list, renders to nothing unless its
# Variable says `enabled`. Its literals hold commas of their own, so it is taken out before the list is split.
_OPT_IN = re.compile(r"\$\{\{ vars\.\w+ == 'enabled' &&.*?\}\}")


def _env_pairs() -> list[str]:
    """The pairs of `--set-env-vars` that every deploy sets, as the workflow source writes them."""
    return _OPT_IN.sub("", _flag("set-env-vars")).split(",")


_MAIL_KEYS = (
    "APP_BASE_URL",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "ACCESS_REQUEST_MAIL_FROM",
    "ACCESS_REQUEST_NOTIFY_TO",
)


def _literal_env() -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in _env_pairs() if "${{" not in pair)


def test_new_secrets_are_referenced_only_behind_the_opt_in_variable():
    secrets_flag = _flag("set-secrets")
    unconditional = re.sub(r"\$\{\{.*?\}\}", "", secrets_flag)
    assert "SMTP_PASSWORD" not in unconditional
    assert "ACCESS_REQUEST_SIGNING_SECRET" not in unconditional
    # ...and the pre-existing ones are still unconditional (the gate did not swallow them).
    for required in (
        "DATABASE_URL=",
        "GEMINI_API_KEY=",
        "GOOGLE_BOOKS_API_KEY=",
        "HARDCOVER_API_KEY=",
    ):
        assert required in unconditional
    (gate,) = [g for g in re.findall(r"\$\{\{(.*?)\}\}", secrets_flag) if "ACCESS_REQUEST_SECRETS" in g]
    assert "vars.ACCESS_REQUEST_SECRETS == 'enabled'" in gate
    assert gate.strip().endswith("|| ''")  # unset Variable → nothing appended
    assert "SMTP_PASSWORD=librarian-smtp-password:latest" in gate
    assert "ACCESS_REQUEST_SIGNING_SECRET=librarian-access-signing-secret:latest" in gate
    assert gate.split("'")[3].startswith(",")  # appended to the list, comma first


def test_workflow_env_plus_opt_in_secrets_yield_a_working_config(monkeypatch):
    """Feed the workflow's literal env values (plus the two secrets) to the code's own
    loader: every name the code reads is one the deploy actually sets."""
    env = _literal_env()
    clear_access_env(monkeypatch)
    for key in _MAIL_KEYS:
        monkeypatch.setenv(key, env[key])
    assert mailer.load_mail_config() is None  # no password yet → mail off, not half-on
    monkeypatch.setenv("SMTP_PASSWORD", "from-secret-manager")
    monkeypatch.setenv("ACCESS_REQUEST_SIGNING_SECRET", SIGNING_SECRET)
    cfg = mailer.load_mail_config()
    assert cfg is not None
    assert cfg.base_url == "https://shelfwright.app"
    # Resend's SMTP relay on its implicit-TLS port — the only mode smtplib.SMTP_SSL speaks.
    assert (cfg.host, cfg.port) == ("smtp.resend.com", 465)
    assert cfg.username == "resend"
    assert cfg.mail_from == "access@shelfwright.app"
    assert cfg.notify_to == "shelfwright.app@gmail.com"
    assert env["SIGNUP_MODE"] == "invite"  # the gate itself is unchanged by this feature


def test_mail_env_values_survive_gcloud_comma_splitting():
    """--set-env-vars splits on every comma and the flag list on whitespace, so a value
    containing either would be silently truncated (and the tail read as another variable)."""
    pairs = _env_pairs()
    assert all("=" in pair for pair in pairs)  # no fragment left over from a split value
    names = [pair.split("=", 1)[0] for pair in pairs]
    assert len(names) == len(set(names))
    env = _literal_env()
    assert {key: env[key] for key in _MAIL_KEYS} == {
        "APP_BASE_URL": "https://shelfwright.app",
        "SMTP_HOST": "smtp.resend.com",
        "SMTP_PORT": "465",
        "SMTP_USERNAME": "resend",
        "ACCESS_REQUEST_MAIL_FROM": "access@shelfwright.app",
        "ACCESS_REQUEST_NOTIFY_TO": "shelfwright.app@gmail.com",
    }
    assert not any(ch.isspace() for key in _MAIL_KEYS for ch in env[key])
    # The password is a secret, never a plain env value.
    assert "SMTP_PASSWORD" not in names and "ACCESS_REQUEST_SIGNING_SECRET" not in names
