"""infra/13-trope-vocabulary-jobs.sh <-> 00-config.sh <-> deploy.yml <-> the tool (ADR-088).

Nothing here runs gcloud. These probes pin what would otherwise fail first at a 03:30 run or a
Monday digest: a job name that drifts between the config, the script and deploy.yml; job
arguments the tool's parser rejects; a new grant or service account where infra/12's suffice;
a trigger left enabled; and an email address written into the repository.
"""

from __future__ import annotations

import re
from pathlib import Path

from agentic_librarian.etl import trope_vocabulary as tool
from test.unit.test_style_rescout_jobs_wiring import _style_jobs_step

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "infra" / "00-config.sh"
SETUP = REPO / "infra" / "13-trope-vocabulary-jobs.sh"
STYLE_SETUP = REPO / "infra" / "12-style-vocabulary-jobs.sh"
_ASSIGNMENT = re.compile(r'^(?:export\s+)?([A-Z_][A-Z0-9_]*)="?(.*?)"?\s*(?:#.*)?$')


def _variables(*paths: Path) -> dict[str, str]:
    values: dict[str, str] = {}

    def expand(raw: str) -> str:
        raw = re.sub(r"\$\{(\w+):-([^}]*)\}", lambda m: values.get(m.group(1)) or m.group(2), raw)
        return re.sub(r"\$\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), raw)

    for path in paths or (CONFIG, SETUP):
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
    assert args[:3] == ["-u", "-m", "agentic_librarian.etl.trope_vocabulary"]
    return args[3:]


def test_config_script_and_deploy_name_the_same_two_jobs_after_the_style_jobs():
    v = _variables()
    jobs = [v["TROPE_DISCRIMINATOR_JOB"], v["TROPE_DIGEST_JOB"]]
    assert jobs == ["trope-vocab-discriminator", "trope-vocab-digest"]
    assert _style_jobs_step()["env"]["STYLE_JOBS"].split()[4:] == jobs
    for literal in jobs:
        assert literal not in _code()
    assert 'gcloud run jobs create "${TROPE_DISCRIMINATOR_JOB}"' in _code()
    assert 'gcloud run jobs create "${TROPE_DIGEST_JOB}"' in _code()


def test_the_discriminator_job_runs_the_capped_run_and_the_digest_job_sends_the_digest():
    run_args = tool.build_parser().parse_args(_job_args("DISCRIMINATOR_ARGS"))
    assert run_args.command == "run" and not run_args.dry_run
    assert run_args.max_grounded_calls == 50 == tool.DEFAULT_MAX_GROUNDED_CALLS
    assert run_args.retry_after_days == 3
    assert run_args.max_grounded_calls // tool.WORST_CASE_GROUNDED_CALLS >= 16
    digest_args = tool.build_parser().parse_args(_job_args("DIGEST_ARGS"))
    assert digest_args.command == "digest" and not digest_args.dry_run


def test_the_jobs_reuse_infra_12s_accounts_and_add_only_the_schedulers_run_grant():
    code = _code()
    assert "gcloud iam service-accounts create" not in code
    assert "add-iam-policy-binding" not in code.replace("gcloud run jobs add-iam-policy-binding", "")
    assert set(re.findall(r'--role="([^"]+)"', code)) == {"roles/run.jobsExecutor"}
    assert '--service-account="${STYLE_VOCAB_JOB_SA}"' in code.split("${TROPE_DIGEST_JOB}")[0]
    assert '--service-account="${STYLE_DIGEST_JOB_SA}"' in code.split('create "${TROPE_DIGEST_JOB}"')[1]
    # The same secrets the style jobs mount, each on the job that needs it.
    assert (
        '--set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GOOGLE_SEARCH_API_KEY=${SECRET_GOOGLE_SEARCH}:latest,'
        'GEMINI_API_KEY=${SECRET_GEMINI}:latest"' in code
    )
    assert '--set-secrets="DATABASE_URL=${SECRET_NAME}:latest,SMTP_PASSWORD=${SECRET_SMTP_PASSWORD}:latest"' in code
    assert "storage" not in code
    # Refuses when infra/12 has not run.
    assert "Run infra/12-style-vocabulary-jobs.sh first" in code


def test_jobs_never_retry_and_triggers_are_created_paused_after_the_style_ones():
    code = _code()
    assert "--max-retries=0" in code and "--tasks=1" in code and "--max-retry-attempts=0" in code
    trigger = code[code.index("create_trigger() {") : code.index("\n}\n", code.index("create_trigger() {"))]
    assert "gcloud scheduler jobs pause" in trigger
    assert code.count('create_trigger "${') == 2
    v = _variables()
    style = _variables(CONFIG, STYLE_SETUP)
    assert (v["DISCRIMINATOR_SCHEDULE"], v["DIGEST_SCHEDULE"], v["SCHEDULE_TIME_ZONE"]) == (
        "30 3 * * *",
        "15 8 * * 1",
        "America/Los_Angeles",
    )
    assert (style["DISCRIMINATOR_SCHEDULE"], style["DIGEST_SCHEDULE"]) == ("0 3 * * *", "0 8 * * 1")
    assert "within 15 minutes of the daily 03:30" in code and "within 15 minutes of the weekly Monday 08:15" in code


def test_no_address_is_in_the_repo_and_the_digest_reads_mail_settings_from_the_service():
    script = SETUP.read_text(encoding="utf-8")
    assert 'gcloud run services describe "${SERVICE}"' in script
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", script)
    assert "does not mount ${SECRET_SMTP_PASSWORD}" in script
    for path in (
        REPO / "src" / "agentic_librarian" / "trope_vocab" / "digest.py",
        REPO / "src" / "agentic_librarian" / "etl" / "trope_vocabulary.py",
    ):
        assert not re.search(r"[\w.+-]+@[\w-]+\.(?:com|app|org|net)", path.read_text(encoding="utf-8"))
