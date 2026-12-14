"""infra/12-style-vocabulary-jobs.sh <-> 00-config.sh <-> deploy.yml <-> the tool (ADR-085).

Nothing here runs gcloud. These probes pin what would otherwise fail first at a 03:00 run or a
Monday digest: a job name that drifts between the config, the script and deploy.yml; job
arguments the tool's parser rejects; a grant broader than the job needs; a trigger left
enabled; and an email address written into the repository instead of read from the service.
"""

from __future__ import annotations

import re
from pathlib import Path

from agentic_librarian.etl import style_vocabulary as tool
from agentic_librarian.style_vocab import discriminator as disc
from test.unit.test_style_rescout_jobs_wiring import _style_jobs_step

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "infra" / "00-config.sh"
SETUP = REPO / "infra" / "12-style-vocabulary-jobs.sh"
_ASSIGNMENT = re.compile(r'^(?:export\s+)?([A-Z_][A-Z0-9_]*)="?(.*?)"?\s*(?:#.*)?$')


def _variables() -> dict[str, str]:
    values: dict[str, str] = {}

    def expand(raw: str) -> str:
        raw = re.sub(r"\$\{(\w+):-([^}]*)\}", lambda m: values.get(m.group(1)) or m.group(2), raw)
        return re.sub(r"\$\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), raw)

    for path in (CONFIG, SETUP):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _ASSIGNMENT.match(line.strip())
            if match and not line.startswith((" ", "\t")):
                values[match.group(1)] = expand(match.group(2))
    return values


def _code() -> str:
    return "\n".join(
        line for line in SETUP.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")
    )


def _job_args(name: str) -> list[str]:
    args = _variables()[name].split(",")
    assert args[:3] == ["-u", "-m", "agentic_librarian.etl.style_vocabulary"]
    return args[3:]


def test_config_script_and_deploy_name_the_same_two_jobs():
    v = _variables()
    jobs = [v["STYLE_DISCRIMINATOR_JOB"], v["STYLE_DIGEST_JOB"]]
    assert jobs == ["style-vocab-discriminator", "style-vocab-digest"]
    assert _style_jobs_step()["env"]["STYLE_JOBS"].split()[2:4] == jobs
    for literal in jobs:
        assert literal not in _code()
    assert 'gcloud run jobs create "${STYLE_DISCRIMINATOR_JOB}"' in _code()
    assert 'gcloud run jobs create "${STYLE_DIGEST_JOB}"' in _code()


def test_the_discriminator_job_runs_the_capped_run_and_the_digest_job_sends_the_digest():
    run_args = tool.build_parser().parse_args(_job_args("DISCRIMINATOR_ARGS"))
    assert run_args.command == "run" and not run_args.dry_run
    assert run_args.max_grounded_calls == 50 == tool.DEFAULT_MAX_GROUNDED_CALLS
    # At least 16 proposals a run even if every one needs every research retry.
    assert run_args.max_grounded_calls // disc.WORST_CASE_GROUNDED_CALLS >= 16
    digest_args = tool.build_parser().parse_args(_job_args("DIGEST_ARGS"))
    assert digest_args.command == "digest" and not digest_args.dry_run


def test_each_job_sa_reads_exactly_the_secrets_its_job_needs():
    code = _code()
    grants = re.findall(
        r'gcloud secrets add-iam-policy-binding "\$\{(\w+)\}" \\\n\s+--member="serviceAccount:\$\{(\w+)\}"', code
    )
    assert sorted(grants) == sorted(
        [
            ("SECRET_NAME", "STYLE_VOCAB_JOB_SA"),
            ("SECRET_GOOGLE_SEARCH", "STYLE_VOCAB_JOB_SA"),
            ("SECRET_GEMINI", "STYLE_VOCAB_JOB_SA"),
            ("SECRET_NAME", "STYLE_DIGEST_JOB_SA"),
            ("SECRET_SMTP_PASSWORD", "STYLE_DIGEST_JOB_SA"),
        ]
    )
    assert code.count("roles/secretmanager.secretAccessor") == 5
    assert (
        '--set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GOOGLE_SEARCH_API_KEY=${SECRET_GOOGLE_SEARCH}:latest,'
        'GEMINI_API_KEY=${SECRET_GEMINI}:latest"' in code
    )
    assert '--set-secrets="DATABASE_URL=${SECRET_NAME}:latest,SMTP_PASSWORD=${SECRET_SMTP_PASSWORD}:latest"' in code
    # No bucket, no project role but Cloud SQL client.
    assert "storage" not in code
    roles = set(re.findall(r'--role="([^"]+)"', code))
    assert roles == {
        "roles/cloudsql.client",
        "roles/secretmanager.secretAccessor",
        "roles/iam.serviceAccountUser",
        "roles/run.jobsExecutor",
    }
    assert _variables()["SECRET_SMTP_PASSWORD"] == "librarian-smtp-password"


def test_jobs_never_retry_triggers_are_created_paused_and_the_scheduler_runs_only_these_jobs():
    code = _code()
    assert "--max-retries=0" in code and "--tasks=1" in code and "--max-retry-attempts=0" in code
    trigger = code[code.index("create_trigger() {") : code.index("\n}\n", code.index("create_trigger() {"))]
    assert "gcloud scheduler jobs pause" in trigger
    assert code.count('create_trigger "${') == 2
    assert 'gcloud run jobs add-iam-policy-binding "${job}"' in code
    assert "projects add-iam-policy-binding" not in code.split("STYLE_VOCAB_SCHEDULER_SA}")[-1]
    v = _variables()
    assert (v["DISCRIMINATOR_SCHEDULE"], v["DIGEST_SCHEDULE"], v["SCHEDULE_TIME_ZONE"]) == (
        "0 3 * * *",
        "0 8 * * 1",
        "America/Los_Angeles",
    )


def test_the_digest_reads_its_mail_settings_from_the_live_service_and_no_address_is_in_the_repo():
    script = SETUP.read_text(encoding="utf-8")
    assert 'gcloud run services describe "${SERVICE}"' in script
    for name in ("ACCESS_REQUEST_NOTIFY_TO", "ACCESS_REQUEST_MAIL_FROM", "SMTP_HOST", "SMTP_USERNAME", "APP_BASE_URL"):
        assert name in _variables()["MAIL_ENV_NAMES"] or name in script
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", script), "an email address in the script"
    for path in (
        REPO / "src" / "agentic_librarian" / "style_vocab" / "digest.py",
        REPO / "src" / "agentic_librarian" / "etl" / "style_vocabulary.py",
    ):
        assert not re.search(r"[\w.+-]+@[\w-]+\.(?:com|app|org|net)", path.read_text(encoding="utf-8"))


def test_the_script_refuses_near_a_fire_time_and_without_mail_on_the_service():
    script = SETUP.read_text(encoding="utf-8")
    assert "within 15 minutes of the daily 03:00" in script and "within 15 minutes of the weekly Monday 08:00" in script
    assert "does not mount ${SECRET_SMTP_PASSWORD}" in script
