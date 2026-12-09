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
from test.access_fakes import MAIL_ENV, SIGNING_SECRET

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


def test_new_secrets_are_referenced_only_behind_the_opt_in_variable():
    secrets_flag = _flag("set-secrets")
    unconditional = re.sub(r"\$\{\{.*?\}\}", "", secrets_flag)
    assert "SMTP_PASSWORD" not in unconditional
    assert "ACCESS_REQUEST_SIGNING_SECRET" not in unconditional
    # ...and the pre-existing ones are still unconditional (the gate did not swallow them).
    for required in ("DATABASE_URL=", "GOOGLE_SEARCH_API_KEY=", "GOOGLE_BOOKS_API_KEY=", "HARDCOVER_API_KEY="):
        assert required in unconditional
    (gate,) = re.findall(r"\$\{\{(.*?)\}\}", secrets_flag)
    assert "vars.ACCESS_REQUEST_SECRETS == 'enabled'" in gate
    assert gate.strip().endswith("|| ''")  # unset Variable → nothing appended
    assert "SMTP_PASSWORD=librarian-smtp-password:latest" in gate
    assert "ACCESS_REQUEST_SIGNING_SECRET=librarian-access-signing-secret:latest" in gate
    assert gate.split("'")[3].startswith(",")  # appended to the list, comma first


def test_workflow_env_plus_opt_in_secrets_yield_a_working_config(monkeypatch):
    """Feed the workflow's literal env values (plus the two secrets) to the code's own
    loader: every name the code reads is one the deploy actually sets."""
    env = dict(pair.split("=", 1) for pair in _flag("set-env-vars").split(",") if "${{" not in pair)
    for key in MAIL_ENV:
        monkeypatch.delenv(key, raising=False)
    for key in ("APP_BASE_URL", "SMTP_USERNAME", "ACCESS_REQUEST_NOTIFY_TO"):
        monkeypatch.setenv(key, env[key])
    assert mailer.load_mail_config() is None  # no password yet → mail off, not half-on
    monkeypatch.setenv("SMTP_PASSWORD", "from-secret-manager")
    monkeypatch.setenv("ACCESS_REQUEST_SIGNING_SECRET", SIGNING_SECRET)
    cfg = mailer.load_mail_config()
    assert cfg is not None
    assert cfg.base_url == "https://shelfwright.app"
    assert (cfg.host, cfg.port) == ("smtp.gmail.com", 465)
    assert env["SIGNUP_MODE"] == "invite"  # the gate itself is unchanged by this feature
