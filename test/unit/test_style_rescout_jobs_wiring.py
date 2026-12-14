"""infra/11-style-rescout-jobs.sh <-> deploy.yml <-> the tool (ADR-081).

None of this can run before the setup script runs against Google Cloud, and the first real
run is a scheduled one at 00:30. These probes pin what would otherwise fail then: a job name
that drifts between the config, the setup script and deploy.yml (the deploy would skip a job
forever and leave it on an old image), job arguments the tool's parser rejects, a pin variable
the tool does not read, and a trigger left enabled. No gcloud command is run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from agentic_librarian.etl import report_store
from agentic_librarian.etl import style_rescout as sr
from agentic_librarian.style_vocab.pipeline import WORST_CASE_CALLS, WORST_CASE_GROUNDED_CALLS

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "infra" / "00-config.sh"
SETUP = REPO_ROOT / "infra" / "11-style-rescout-jobs.sh"
DEPLOY = REPO_ROOT / ".github" / "workflows" / "deploy.yml"

_ASSIGNMENT = re.compile(r'^(?:export\s+)?([A-Z_][A-Z0-9_]*)="?(.*?)"?\s*(?:#.*)?$')


def _variables() -> dict[str, str]:
    """The shell variables the two scripts assign, resolved the way bash would with an
    empty environment (`${X:-default}` takes the default; PROJECT_ID its default)."""
    values: dict[str, str] = {}

    def expand(raw: str) -> str:
        raw = re.sub(r"\$\(\((\w+) \* (\d+)\)\)", lambda m: str(int(values[m.group(1)]) * int(m.group(2))), raw)
        raw = re.sub(r"\$\{(\w+):-([^}]*)\}", lambda m: values.get(m.group(1)) or m.group(2), raw)
        return re.sub(r"\$\{(\w+)\}", lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), raw)

    for path in (CONFIG, SETUP):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _ASSIGNMENT.match(line.strip())
            if match and not line.startswith((" ", "\t")):
                values[match.group(1)] = expand(match.group(2))
    return values


def _job_args(name: str) -> list[str]:
    """A job's fixed arguments after `python -u -m <module>`, as Cloud Run passes them."""
    args = _variables()[name].split(",")
    assert args[:3] == ["-u", "-m", "agentic_librarian.etl.style_rescout"]
    return args[3:]


def _style_jobs_step() -> dict:
    steps = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    (step,) = [s for s in steps if s.get("name") == "Point the style jobs at the new image"]
    return step


def test_the_config_setup_script_and_deploy_name_the_same_two_jobs():
    v = _variables()
    jobs = [v["STYLE_APPLY_JOB"], v["STYLE_SWEEP_JOB"]]
    assert jobs == ["style-rescout-apply", "style-thin-sweep"]
    # The style vocabulary jobs (infra/12) follow them; test_style_vocabulary_jobs_wiring.py.
    assert _style_jobs_step()["env"]["STYLE_JOBS"].split()[:2] == jobs
    setup = SETUP.read_text(encoding="utf-8")
    # The setup script's commands name the jobs only through the config's variables.
    code = "\n".join(line for line in setup.splitlines() if not line.lstrip().startswith("#"))
    for literal in jobs:
        assert literal not in code
    assert 'gcloud run jobs create "${STYLE_APPLY_JOB}"' in setup
    assert 'gcloud run jobs create "${STYLE_SWEEP_JOB}"' in setup


def test_deploy_updates_each_job_to_the_image_it_just_deployed_and_skips_missing_jobs():
    script = _style_jobs_step()["run"]
    assert '--image="${IMAGE}"' in script
    assert "gcloud run jobs list" in script and "skipped" in script
    # The lookup is captured before the loop: a failed list fails the step under bash -e.
    assert script.index('existing="$(gcloud run jobs list') < script.index("for job in")


def test_the_reports_bucket_is_its_own_not_the_backups_bucket():
    v = _variables()
    assert v["STYLE_REPORTS_BUCKET"] == "gs://agentic-librarian-prod-style-reports"
    assert v["STYLE_REPORTS_BUCKET"] != v["BUCKET"]
    assert v["STYLE_APPROVED_REPORT"].startswith(v["STYLE_REPORTS_BUCKET"] + "/")


def test_the_apply_jobs_fixed_arguments_are_a_pinned_capped_apply_of_the_approved_report():
    v = _variables()
    args = sr.build_parser().parse_args(_job_args("APPLY_ARGS"))
    assert args.apply and args.require_report_sha256
    assert args.report == v["STYLE_APPROVED_REPORT"]
    assert isinstance(report_store.parse_location(args.report), report_store.GcsLocation)
    assert args.max_grounded_calls == 1200
    # The grounded cap is the one that binds.
    assert args.max_calls // WORST_CASE_CALLS >= args.max_grounded_calls // WORST_CASE_GROUNDED_CALLS
    assert args.max_calls == args.max_grounded_calls * WORST_CASE_CALLS
    assert args.concurrency == sr.DEFAULT_CONCURRENCY
    assert sr.STAMP not in args.report


def test_the_sweep_jobs_fixed_arguments_write_a_new_report_each_run():
    v = _variables()
    args = sr.build_parser().parse_args(_job_args("SWEEP_ARGS"))
    assert args.sweep and (args.limit, args.max_calls, args.max_grounded_calls) == (200, 1600, 300)
    assert sr.STAMP in args.report and args.report.startswith(v["STYLE_REPORTS_BUCKET"] + "/")
    from datetime import UTC, datetime

    stamped = sr.plan_location(args.report, datetime(2026, 12, 14, tzinfo=UTC))
    assert isinstance(report_store.parse_location(stamped), report_store.GcsLocation)


def test_the_apply_job_refuses_until_the_owner_pins_a_report():
    setup = SETUP.read_text(encoding="utf-8")
    assert f"{sr.REPORT_SHA256_ENV}=${{UNAPPROVED_PIN}}" in setup
    with pytest.raises(sr.RescoutRefusedError, match="not a SHA-256"):
        sr.check_report_pin("a" * 64, _variables()["UNAPPROVED_PIN"], required=True)


def test_jobs_never_retry_and_triggers_are_created_paused():
    setup = SETUP.read_text(encoding="utf-8")
    assert "--max-retries=0" in setup and "--tasks=1" in setup
    trigger = setup[setup.index("create_trigger() {") : setup.index("\n}\n", setup.index("create_trigger() {"))]
    assert "gcloud scheduler jobs create http" in trigger and "gcloud scheduler jobs pause" in trigger
    assert setup.count('create_trigger "${') == 2
    assert 'SCHEDULE_TIME_ZONE="America/Los_Angeles"' in setup
    assert "gcloud services enable cloudscheduler.googleapis.com" in setup
    # The scheduler may run these jobs and nothing else: the role is bound per job.
    assert '--role="roles/run.jobsExecutor"' in setup
    assert "projects add-iam-policy-binding" not in setup.split("STYLE_SCHEDULER_SA}")[-1]


def test_the_job_sa_reads_exactly_two_secrets():
    setup = SETUP.read_text(encoding="utf-8")
    assert 'for secret in "${SECRET_NAME}" "${SECRET_GEMINI}"; do' in setup
    assert setup.count("secretmanager.secretAccessor") == 1
    assert '--set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GEMINI_API_KEY=${SECRET_GEMINI}:latest"' in setup


# --- the deploy step's script, executed against a stub gcloud (jq runs for real) -----------------------

GCLOUD_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"${STUB_DIR}/calls.log"
if [ "$1 $2 $3" = "run jobs list" ]; then
  cat "${STUB_DIR}/list.json"
  exit "$(cat "${STUB_DIR}/list.exit")"
fi
exit 0
"""


def _run_style_jobs_step(tmp_path: Path, listing: str, list_exit: int = 0):
    from test.unit.test_deploy_rollback_wiring import BASH

    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "gcloud").write_bytes(GCLOUD_STUB.encode("utf-8"))
    (stub / "gcloud").chmod(0o755)
    (stub / "list.json").write_text(listing, encoding="utf-8")
    (stub / "list.exit").write_text(str(list_exit), encoding="utf-8")
    script = tmp_path / "step.sh"
    # A shell function, not PATH: a real gcloud must be impossible here.
    script.write_bytes(('gcloud() { "${STUB_DIR}/gcloud" "$@"; }\n' + _style_jobs_step()["run"]).encode("utf-8"))
    env = dict(os.environ)
    env.update(
        STUB_DIR=stub.as_posix(),
        GCP_PROJECT_ID="stub-project",
        STYLE_JOBS=_style_jobs_step()["env"]["STYLE_JOBS"],
        GEMINI_JOBS=_style_jobs_step()["env"]["GEMINI_JOBS"],
        IMAGE="us-central1-docker.pkg.dev/stub/librarian/librarian-api:abc123",
    )
    # `bash -e` is what GitHub Actions uses for a `run:` step with no explicit shell.
    result = subprocess.run([BASH, "-e", script.as_posix()], env=env, capture_output=True, text=True, check=False)
    log = stub / "calls.log"
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return result, [call for call in calls if call.startswith("run jobs update")]


def _needs_bash_and_jq() -> None:
    from test.unit.test_deploy_rollback_wiring import BASH

    if BASH is None or shutil.which("jq") is None:
        pytest.skip("needs bash and jq (CI runners have both)")


V1_BOTH = '[{"metadata": {"name": "style-rescout-apply"}}, {"metadata": {"name": "style-thin-sweep"}}]'
V2_APPLY = '[{"name": "projects/p/locations/us-central1/jobs/style-rescout-apply"}]'
OTHER = '[{"metadata": {"name": "style-thin-sweep-old"}}]'


@pytest.mark.parametrize(
    ("listing", "updated"),
    [
        (V1_BOTH, ["style-rescout-apply", "style-thin-sweep"]),
        (V2_APPLY, ["style-rescout-apply"]),
        ("[]", []),  # before infra/11 runs: the deploy still succeeds
        (OTHER, []),  # a name that only starts the same is not the job
    ],
)
def test_the_deploy_step_updates_exactly_the_jobs_that_exist(tmp_path, listing, updated):
    _needs_bash_and_jq()
    result, updates = _run_style_jobs_step(tmp_path, listing)
    assert result.returncode == 0, result.stderr
    assert [call.split()[3] for call in updates] == updated
    for call in updates:
        assert "--image=us-central1-docker.pkg.dev/stub/librarian/librarian-api:abc123" in call
    for job in set(_style_jobs_step()["env"]["STYLE_JOBS"].split()) - set(updated):
        assert f"Cloud Run job {job} does not exist yet" in result.stdout


GEMINI_JOBS = {"style-rescout-apply", "style-thin-sweep", "style-vocab-discriminator", "trope-vocab-discriminator"}
GEMINI_MOUNT = "--update-secrets=GEMINI_API_KEY=librarian-gemini-key:latest"
# The infra scripts mounted the Custom Search key on these jobs; the deploy takes it off (ADR-090).
OLD_KEY_REMOVAL = "--remove-secrets=GOOGLE_SEARCH_API_KEY"


def test_the_deploy_step_names_exactly_the_jobs_that_call_gemini():
    env = _style_jobs_step()["env"]
    assert set(env["GEMINI_JOBS"].split()) == GEMINI_JOBS
    assert set(env["STYLE_JOBS"].split()) > GEMINI_JOBS
    assert GEMINI_MOUNT in _style_jobs_step()["run"]


def test_the_deploy_step_mounts_the_gemini_key_and_drops_the_old_key_on_the_gemini_jobs_only(tmp_path):
    _needs_bash_and_jq()
    every_job = _style_jobs_step()["env"]["STYLE_JOBS"].split()
    listing = json.dumps([{"metadata": {"name": job}} for job in every_job])

    result, updates = _run_style_jobs_step(tmp_path, listing)

    assert result.returncode == 0, result.stderr
    assert [call.split()[3] for call in updates] == every_job
    for call in updates:
        job = call.split()[3]
        assert "--image=us-central1-docker.pkg.dev/stub/librarian/librarian-api:abc123" in call
        assert (GEMINI_MOUNT in call.split()) is (job in GEMINI_JOBS), job
        assert (OLD_KEY_REMOVAL in call.split()) is (job in GEMINI_JOBS), job


def test_a_failed_job_lookup_fails_the_deploy_step_instead_of_skipping(tmp_path):
    _needs_bash_and_jq()
    result, updates = _run_style_jobs_step(tmp_path, "", list_exit=1)
    assert result.returncode != 0
    assert updates == [] and "does not exist yet" not in result.stdout
