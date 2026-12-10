"""deploy.yml auto-rollback wiring (GH #114, ADR-067).

deploy.yml only ever runs on main, so these steps cannot be exercised before merge. The probes
pin the properties the design depends on: the rollback target is recorded before the deploy,
traffic is released to the new revision before the smoke, and the rollback fires only for a
deployed revision whose smoke failed. The jq expression is executed for real wherever jq exists
(CI runners); the gcloud calls themselves are not run by any test.
"""

import json
import re
import shutil
import subprocess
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


def test_deploy_records_the_rollback_target_before_deploying_and_rolls_back_last():
    steps = _deploy_steps()
    previous = _index(steps, step_id="previous")
    deploy = _index(steps, step_id="deploy")
    to_latest = _index(steps, name_contains="Route traffic to the new revision")
    smoke = _index(steps, step_id="smoke")
    rollback = _index(steps, name_contains="Roll back to the previous revision")
    assert previous < deploy < to_latest < smoke < rollback == len(steps) - 1
    assert "--to-latest" in steps[to_latest]["run"]


def test_rollback_runs_only_when_a_deployed_revision_failed_its_smoke():
    rollback = _deploy_steps()[-1]
    condition = rollback["if"]
    for clause in ("failure()", "steps.deploy.outcome == 'success'", "steps.smoke.outcome == 'failure'"):
        assert clause in condition
    assert rollback["env"]["PREVIOUS_REVISION"] == "${{ steps.previous.outputs.revision }}"
    script = rollback["run"]
    assert '--to-revisions="${PREVIOUS_REVISION}=100"' in script
    # No recorded target -> refuse loudly rather than guess a revision.
    assert script.index('-z "${PREVIOUS_REVISION}"') < script.index("update-traffic")
    assert "exit 1" in script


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
