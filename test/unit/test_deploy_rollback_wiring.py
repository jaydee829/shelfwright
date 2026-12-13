"""deploy.yml auto-rollback wiring (GH #114, ADR-067).

deploy.yml only ever runs on main, so these steps cannot be exercised before merge. The probes
pin the properties the design depends on: the rollback target is recorded before the deploy,
traffic is released to the new revision before the smoke, and nothing can turn a failed deploy
green. The last step's script is executed against stub gcloud/curl for each outcome, and the jq
expression runs for real wherever jq exists (CI runners). No test calls the real gcloud.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_YML = REPO_ROOT / ".github" / "workflows" / "deploy.yml"


def _deploy_steps() -> list[dict]:
    doc = yaml.safe_load(DEPLOY_YML.read_text(encoding="utf-8"))
    return doc["jobs"]["deploy"]["steps"]


def _index(steps: list[dict], *, step_id: str | None = None, name_contains: str | None = None) -> int:
    hits = [
        i
        for i, s in enumerate(steps)
        if (step_id and s.get("id") == step_id) or (name_contains and name_contains in s.get("name", ""))
    ]
    assert len(hits) == 1, f"expected one step for {step_id or name_contains}, found {len(hits)}"
    return hits[0]


def _rollback_step() -> dict:
    steps = _deploy_steps()
    return steps[_index(steps, name_contains="Roll back to the previous revision")]


def test_deploy_records_the_rollback_target_before_deploying_and_rolls_back_last():
    steps = _deploy_steps()
    previous = _index(steps, step_id="previous")
    deploy = _index(steps, step_id="deploy")
    to_latest = _index(steps, name_contains="Route traffic to the new revision")
    smoke = _index(steps, step_id="smoke")
    rollback = _index(steps, name_contains="Roll back to the previous revision")
    assert previous < deploy < to_latest < smoke < rollback
    assert "--to-latest" in steps[to_latest]["run"]
    # The rollback must see a failure of every step that says anything about the new
    # revision. The one step after it only moves the style re-scout jobs to the verified
    # image (ADR-081): it runs on success alone, so a failed smoke skips it, and its own
    # failure leaves the job red without anything to roll back.
    after = steps[rollback + 1 :]
    assert [s["name"] for s in after] == ["Point the style re-scout jobs at the new image"]
    assert all("if" not in s for s in after)


def test_no_step_can_turn_a_failed_deploy_green():
    # The rollback step runs under failure(); the job stays red only because nothing swallows
    # the failure that triggered it.
    doc = yaml.safe_load(DEPLOY_YML.read_text(encoding="utf-8"))
    assert "continue-on-error" not in doc["jobs"]["deploy"]
    assert not any("continue-on-error" in step for step in _deploy_steps())


def test_last_step_runs_for_any_failure_after_a_successful_deploy():
    rollback = _rollback_step()
    condition = rollback["if"]
    assert "failure()" in condition and "steps.deploy.outcome == 'success'" in condition
    # Not gated on the smoke outcome: a failed traffic-routing or token step must be reported too.
    assert "steps.smoke.outcome" not in condition
    assert rollback["env"] == {
        "GCP_PROJECT_ID": "${{ vars.GCP_PROJECT_ID }}",
        "PREVIOUS_REVISION": "${{ steps.previous.outputs.revision }}",
        "SMOKE_OUTCOME": "${{ steps.smoke.outcome }}",
        "SERVICE_URL": "${{ steps.deploy.outputs.url }}",
        "SMOKE_TOKEN": "${{ steps.smoke-token.outputs.id_token }}",
    }


# --- the last step's script, executed against stub gcloud/curl ------------------------------

STUB_TOOL = """#!/usr/bin/env bash
printf '%s %s\\n' "$(basename "$0")" "$*" >>"${STUB_DIR}/calls.log"
exit "$(cat "${STUB_DIR}/$(basename "$0").exit" 2>/dev/null || echo 0)"
"""


def _bash() -> str | None:
    if sys.platform == "win32":
        git_bash = Path(os.environ.get("PROGRAMFILES", r"C:\\Program Files")) / "Git" / "bin" / "bash.exe"
        return str(git_bash) if git_bash.is_file() else None
    return shutil.which("bash")


BASH = _bash()


def _run_last_step(tmp_path: Path, *, smoke: str, previous: str, gcloud_exit: int = 0, curl_exit: int = 0):
    stub = tmp_path / "stub"
    stub.mkdir()
    for tool, code in (("gcloud", gcloud_exit), ("curl", curl_exit)):
        (stub / tool).write_bytes(STUB_TOOL.encode("utf-8"))
        (stub / tool).chmod(0o755)
        (stub / f"{tool}.exit").write_text(str(code), encoding="utf-8")
    script = tmp_path / "step.sh"
    # Shell functions rather than PATH: Git Bash puts its own bin directory (with a real curl)
    # ahead of anything inherited, and a real network call must be impossible here.
    shims = 'gcloud() { "${STUB_DIR}/gcloud" "$@"; }\ncurl() { "${STUB_DIR}/curl" "$@"; }\n'
    script.write_bytes((shims + _rollback_step()["run"]).encode("utf-8"))
    env = dict(os.environ)
    env.update(
        STUB_DIR=stub.as_posix(),
        GCP_PROJECT_ID="stub-project",
        PREVIOUS_REVISION=previous,
        SMOKE_OUTCOME=smoke,
        SERVICE_URL="https://service.invalid",
        SMOKE_TOKEN="stub-token",
    )
    # `bash -e` is what GitHub Actions uses for a `run:` step with no explicit shell.
    result = subprocess.run(
        [BASH, "-e", script.as_posix()], env=env, capture_output=True, text=True, encoding="utf-8", check=False
    )
    log = stub / "calls.log"
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, calls


@pytest.mark.skipif(BASH is None, reason="no usable bash on this machine")
@pytest.mark.parametrize(
    ("case", "kwargs", "exit_code", "routes_back", "message"),
    [
        ("rolled-back", {"smoke": "failure", "previous": "api-00041"}, 0, True, "answers /health"),
        ("target-unhealthy", {"smoke": "failure", "previous": "api-00041", "curl_exit": 22}, 1, True, "probably DOWN"),
        ("rollback-fails", {"smoke": "failure", "previous": "api-00041", "gcloud_exit": 1}, 1, True, "ROLLBACK FAILED"),
        ("no-target", {"smoke": "failure", "previous": ""}, 1, False, "NOT rolled back"),
        ("smoke-never-ran", {"smoke": "skipped", "previous": "api-00041"}, 1, False, "NOT verified"),
    ],
    ids=lambda v: v if isinstance(v, str) and " " not in v else None,
)
def test_last_step_outcomes(tmp_path, case, kwargs, exit_code, routes_back, message):
    result, calls = _run_last_step(tmp_path, **kwargs)
    assert result.returncode == exit_code, result.stdout + result.stderr
    assert message in result.stdout
    assert "::error::" in result.stdout, "every path through this step must leave an error annotation"
    traffic_calls = [c for c in calls if c.startswith("gcloud ") and "update-traffic" in c]
    assert bool(traffic_calls) == routes_back
    if routes_back:
        (call,) = traffic_calls
        assert "--to-revisions=api-00041=100" in call and "--project=stub-project" in call
    # A rollback is only reported as good after the target was actually probed.
    assert any(c.startswith("curl ") for c in calls) == (case in {"rolled-back", "target-unhealthy"})


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed (CI runners have it)")
@pytest.mark.parametrize(
    ("service", "expected"),
    [
        (
            {"status": {"traffic": [{"revisionName": "api-00042-abc", "percent": 100, "latestRevision": True}]}},
            "api-00042-abc",
        ),
        ({"status": {"traffic": [{"revisionName": "a", "percent": 100}, {"revisionName": "b", "tag": "canary"}]}}, "a"),
        ({"status": {"traffic": [{"revisionName": "a", "percent": 50}, {"revisionName": "b", "percent": 50}]}}, ""),
        ({"status": {}}, ""),
    ],
    ids=["single", "tagged-extra", "split", "no-traffic"],
)
def test_rollback_target_expression_picks_only_a_revision_serving_everything(service, expected):
    run = _deploy_steps()[_index(_deploy_steps(), step_id="previous")]["run"]
    (expression,) = re.findall(r"jq -r '([^']+)'", run)
    result = subprocess.run(
        ["jq", "-r", expression], input=json.dumps(service), capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == expected
