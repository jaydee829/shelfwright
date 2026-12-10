"""Monitoring wiring (GH #114, ADR-067).

Nothing here talks to GCP. The probes cover what can be checked offline: the alert-policy
templates have the structure the Monitoring API documents, every placeholder they use is one
`infra/10-monitoring.sh` renders, and the script's plan -> apply round trip (driven against a
recording stub `gcloud`) creates on a clean project, updates in place on a re-run, and mutates
nothing in the print modes. Whether Cloud Monitoring *accepts* a filter or metric type is only
known at apply time - see docs/runbooks/monitoring-alerts.md, "What was not validated".
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
SCRIPT = INFRA / "10-monitoring.sh"
POLICY_DIR = INFRA / "monitoring" / "policies"
POLICY_FILES = sorted(POLICY_DIR.glob("*.json"))
RUNBOOK = REPO_ROOT / "docs" / "runbooks" / "monitoring-alerts.md"

CHANNEL_PLACEHOLDER = "${NOTIFICATION_CHANNEL}"
PLACEHOLDER = re.compile(r"\$\{([A-Z_]+)\}")

# metric type -> monitored resource type, as listed in Google's metrics reference on
# 2026-12-09 (URLs in the runbook). A typo in a template fails here instead of at apply time.
DOCUMENTED_METRICS = {
    "monitoring.googleapis.com/uptime_check/check_passed": "uptime_url",
    "monitoring.googleapis.com/uptime_check/time_until_ssl_cert_expires": "uptime_url",
    "run.googleapis.com/request_count": "cloud_run_revision",
    "run.googleapis.com/container/memory/utilizations": "cloud_run_revision",
    "cloudtasks.googleapis.com/queue/depth": "cloud_tasks_queue",
    "cloudtasks.googleapis.com/queue/task_attempt_count": "cloud_tasks_queue",
    "cloudsql.googleapis.com/database/disk/utilization": "cloudsql_database",
    "cloudsql.googleapis.com/database/postgresql/num_backends": "cloudsql_database",
    "cloudsql.googleapis.com/database/cpu/utilization": "cloudsql_database",
}
EXPECTED_POLICY_KEYS = {
    "uptime-health",
    "uptime-ssl-expiry",
    "run-5xx-ratio",
    "run-memory",
    "run-instance-terminated",
    "run-revision-failed",
    "tasks-queue-depth",
    "tasks-attempt-failures",
    "sql-disk",
    "sql-connections",
    "sql-cpu",
}


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _seconds(duration: str) -> int:
    match = re.fullmatch(r"(\d+)s", duration)
    assert match, f"not a seconds duration: {duration!r}"
    return int(match.group(1))


def _script_placeholders() -> set[str]:
    return set(re.findall(r"s\|\\\$\{([A-Z_]+)\}\|", SCRIPT.read_text(encoding="utf-8")))


policy_param = pytest.mark.parametrize("path", POLICY_FILES, ids=lambda p: p.stem)


def test_every_alert_the_issue_asks_for_has_a_policy_file():
    assert {p.stem for p in POLICY_FILES} == EXPECTED_POLICY_KEYS


@policy_param
def test_policy_notifies_the_channel_placeholder_and_is_keyed_by_filename(path):
    policy = _load(path)
    assert policy["notificationChannels"] == [CHANNEL_PLACEHOLDER]
    # The script finds a policy to update by this label; a mismatch would duplicate on re-run.
    assert policy["userLabels"] == {"managed_by": "infra-10-monitoring", "policy_key": path.stem}
    assert re.fullmatch(r"[a-z][a-z0-9_-]{0,62}", path.stem)
    assert policy["enabled"] is True
    assert policy["displayName"].startswith("shelfwright: ")
    assert policy["severity"] in {"CRITICAL", "ERROR", "WARNING"}
    assert "name" not in policy, "create rejects a policy that carries a resource name"


@policy_param
def test_policy_never_contains_an_address_or_an_unknown_placeholder(path):
    text = path.read_text(encoding="utf-8")
    assert "@" not in text, "no email address may be committed (public repo)"
    assert set(PLACEHOLDER.findall(text)) <= _script_placeholders()


@policy_param
def test_policy_documentation_points_at_an_existing_runbook_section(path):
    doc = _load(path)["documentation"]
    assert doc["mimeType"] == "text/markdown"
    assert doc["subject"].strip()
    assert len(doc["content"].encode("utf-8")) <= 8192
    anchor = f"monitoring-alerts.md#{path.stem}"
    assert anchor in doc["content"]
    assert f'<a id="{path.stem}"></a>' in RUNBOOK.read_text(encoding="utf-8")


@policy_param
def test_policy_conditions_have_documented_shape(path):
    policy = _load(path)
    conditions = policy["conditions"]
    assert 1 <= len(conditions) <= 6
    kinds = {key for c in conditions for key in c if key.startswith("condition")}
    assert len(kinds) == 1, "do not mix log-match and metric conditions in one policy"
    strategy = policy["alertStrategy"]
    assert _seconds(strategy["autoClose"]) >= 1800

    if kinds == {"conditionMatchedLog"}:
        # Log-match rules: exactly one condition, OR, and a mandatory notification rate limit.
        assert len(conditions) == 1
        assert policy["combiner"] == "OR"
        assert _seconds(strategy["notificationRateLimit"]["period"]) >= 300
        log_filter = conditions[0]["conditionMatchedLog"]["filter"]
        assert 'resource.type="cloud_run_revision"' in log_filter
        assert 'resource.labels.service_name="${SERVICE}"' in log_filter
        return

    assert kinds == {"conditionThreshold"}
    assert "notificationRateLimit" not in strategy, "only implemented for log-match policies"
    assert policy["combiner"] in {"OR", "AND"}
    for condition in conditions:
        assert condition["displayName"].strip()
        threshold = condition["conditionThreshold"]
        metric_filter = threshold["filter"]
        assert len(metric_filter) <= 2048
        (metric,) = re.findall(r'metric\.type="([^"]+)"', metric_filter)
        (resource,) = re.findall(r'resource\.type="([^"]+)"', metric_filter)
        assert DOCUMENTED_METRICS.get(metric) == resource, f"{metric} on {resource} is not in the verified list"
        assert threshold["comparison"] in {"COMPARISON_GT", "COMPARISON_LT"}
        assert isinstance(threshold["thresholdValue"], int | float)
        assert _seconds(threshold["duration"]) % 60 == 0
        for aggregation in threshold["aggregations"] + threshold.get("denominatorAggregations", []):
            assert 60 <= _seconds(aggregation["alignmentPeriod"]) <= 90000
            assert aggregation["perSeriesAligner"] != "ALIGN_NONE"
            assert ("crossSeriesReducer" in aggregation) == ("groupByFields" in aggregation)
        if "denominatorFilter" in threshold:
            # Ratio: numerator and denominator must align identically or the API rejects it.
            assert threshold["denominatorAggregations"] == threshold["aggregations"]
            assert f'metric.type="{metric}"' in threshold["denominatorFilter"]
            assert 0 < threshold["thresholdValue"] < 1


def test_cloud_run_policies_are_scoped_to_the_service():
    for path in POLICY_FILES:
        for condition in _load(path)["conditions"]:
            metric_filter = condition.get("conditionThreshold", {}).get("filter", "")
            if 'resource.type="cloud_run_revision"' in metric_filter:
                assert 'resource.label.service_name="${SERVICE}"' in metric_filter, path.stem


def test_uptime_policies_are_tied_to_the_check_the_script_creates():
    for stem in ("uptime-health", "uptime-ssl-expiry"):
        (condition,) = _load(POLICY_DIR / f"{stem}.json")["conditions"]
        assert 'metric.label.check_id="${UPTIME_CHECK_ID}"' in condition["conditionThreshold"]["filter"]


def test_5xx_policy_needs_both_a_ratio_and_a_count_floor():
    # One cold-start 5xx on an idle service is a 100% ratio; the AND-ed count floor is what
    # keeps that from alerting.
    policy = _load(POLICY_DIR / "run-5xx-ratio.json")
    assert policy["combiner"] == "AND"
    ratio, floor = (c["conditionThreshold"] for c in policy["conditions"])
    assert "denominatorFilter" in ratio and "denominatorFilter" not in floor
    assert floor["thresholdValue"] >= _deliberate_503s_per_book()


def _deliberate_503s_per_book() -> int:
    source = (REPO_ROOT / "src" / "agentic_librarian" / "api" / "internal.py").read_text(encoding="utf-8")
    (value,) = re.findall(r"^GIVE_UP_AFTER_RETRIES = (\d+)$", source, flags=re.MULTILINE)
    return int(value)


def test_task_failure_alert_tolerates_two_books_failing_by_design():
    # The enrich worker answers 503 that many times per unenrichable book before giving up, and
    # the queue has no backoff configured, so they can all land in one window.
    (condition,) = _load(POLICY_DIR / "tasks-attempt-failures.json")["conditions"]
    assert condition["conditionThreshold"]["thresholdValue"] >= 2 * _deliberate_503s_per_book()


# --- the script, driven against a recording stub gcloud ------------------------------------

STUB_GCLOUD = r"""#!/usr/bin/env bash
# Records every call; answers the three list commands from state files; "creates" by
# appending to that state so the script's post-create lookup succeeds.
printf '%s\n' "$*" >>"${STUB_DIR}/calls.log"
args=" $* "
case "${args}" in
  *" channels list "*) cat "${STUB_DIR}/channels.tsv" 2>/dev/null || true ;;
  *" channels create "*)
    printf 'projects/stub/notificationChannels/111\temail\t%s\n' "${STUB_EMAIL}" >>"${STUB_DIR}/channels.tsv" ;;
  *" uptime list-configs "*) cat "${STUB_DIR}/uptime.tsv" 2>/dev/null || true ;;
  *" uptime create "*)
    printf 'projects/stub/uptimeCheckConfigs/shelfwright-health-abc123\tshelfwright-health\n' >>"${STUB_DIR}/uptime.tsv" ;;
  *" policies list "*) cat "${STUB_DIR}/policies.tsv" 2>/dev/null || true ;;
  *" policies create "* | *" policies update "*)
    for a in "$@"; do
      case "${a}" in --policy-from-file=*) cp "${a#--policy-from-file=}" "${STUB_DIR}/sent/" ;; esac
    done ;;
esac
"""
EMAIL = "ops-alerts@example.org"
MUTATING = re.compile(r"\b(create|update|delete|enable|set|add-iam-policy-binding)\b")


def _bash() -> str | None:
    if sys.platform == "win32":
        # `bash` on PATH may be WSL's launcher, which cannot see a Windows temp dir as-is.
        git_bash = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        return str(git_bash) if git_bash.is_file() else None
    return shutil.which("bash")


BASH = _bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="no usable bash on this machine")


class Stub:
    """A temp dir holding a fake gcloud plus the state and the log it writes."""

    def __init__(self, root: Path):
        self.dir = root / "stub"
        (self.dir / "sent").mkdir(parents=True)
        gcloud = self.dir / "gcloud"
        gcloud.write_bytes(STUB_GCLOUD.encode("utf-8"))
        gcloud.chmod(0o755)

    def run(self, *args: str, email: str | None = EMAIL) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in {"ALERT_EMAIL", "INFRA_OFFLINE", "PROJECT_ID"}}
        env["PATH"] = f"{self.dir}{os.pathsep}{env['PATH']}"
        env["STUB_DIR"] = self.dir.as_posix()
        env["STUB_EMAIL"] = EMAIL
        if email is not None:
            env["ALERT_EMAIL"] = email
        return subprocess.run(
            [BASH, SCRIPT.as_posix(), *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            timeout=120,
            check=False,
        )

    def calls(self) -> list[str]:
        log = self.dir / "calls.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def mutating_calls(self) -> list[str]:
        # `config set project` is 00-config.sh's local-only project pin, not a GCP change.
        return [c for c in self.calls() if MUTATING.search(c) and not c.startswith("config set project ")]

    def sent(self) -> dict[str, dict]:
        return {p.stem: _load(p) for p in (self.dir / "sent").glob("*.json")}

    def seed_policies(self, rows: list[tuple[str, str]]) -> None:
        (self.dir / "policies.tsv").write_text("".join(f"{n}\t{k}\n" for n, k in rows), encoding="utf-8")


@pytest.fixture
def stub(tmp_path):
    return Stub(tmp_path)


@needs_bash
def test_script_is_valid_bash():
    result = subprocess.run([BASH, "-n", SCRIPT.as_posix()], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


@needs_bash
def test_render_only_never_calls_gcloud_and_leaves_no_placeholder(stub):
    result = stub.run("--render-only", email=None)
    assert result.returncode == 0, result.stderr
    assert stub.calls() == []
    assert result.stdout.count("### ") == len(POLICY_FILES)
    assert "${" not in result.stdout
    assert 'resource.label.service_name=\\"librarian-api\\"' in result.stdout


@needs_bash
def test_dry_run_reads_but_changes_nothing(stub):
    result = stub.run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert stub.calls(), "dry-run should look up what exists"
    assert stub.mutating_calls() == []
    assert stub.sent() == {}
    assert result.stdout.count("WOULD RUN: gcloud monitoring policies create") == len(POLICY_FILES)
    assert "WOULD RUN: gcloud beta monitoring channels create" in result.stdout
    assert "WOULD RUN: gcloud monitoring uptime create" in result.stdout
    assert "nothing was changed" in result.stdout


@needs_bash
def test_apply_on_a_clean_project_creates_everything_fully_rendered(stub):
    result = stub.run()
    assert result.returncode == 0, result.stderr
    calls = stub.calls()
    assert sum("monitoring channels create" in c for c in calls) == 1
    assert sum("monitoring uptime create" in c for c in calls) == 1
    assert sum("monitoring policies create" in c for c in calls) == len(POLICY_FILES)
    assert not any("monitoring policies update" in c for c in calls)

    (uptime_create,) = [c for c in calls if "monitoring uptime create" in c]
    for flag in ("--protocol=https", "--path=/health", "--validate-ssl=true", "host=shelfwright.app"):
        assert flag in uptime_create
    (channel_create,) = [c for c in calls if "monitoring channels create" in c]
    assert f"email_address={EMAIL}" in channel_create and "--type=email" in channel_create

    sent = stub.sent()
    assert set(sent) == EXPECTED_POLICY_KEYS
    for key, policy in sent.items():
        assert policy["notificationChannels"] == ["projects/stub/notificationChannels/111"], key
        assert "${" not in json.dumps(policy), key
    health_filter = sent["uptime-health"]["conditions"][0]["conditionThreshold"]["filter"]
    assert 'check_id="shelfwright-health-abc123"' in health_filter
    # Every call names the project, so the operator's ambient gcloud project never matters.
    assert all("--project=agentic-librarian-prod" in c for c in calls if not c.startswith("config set"))


@needs_bash
def test_second_apply_updates_in_place_instead_of_duplicating(stub):
    assert stub.run().returncode == 0
    stub.seed_policies(
        [(f"projects/stub/alertPolicies/{i}", key) for i, key in enumerate(sorted(EXPECTED_POLICY_KEYS))]
    )
    (stub.dir / "calls.log").unlink()

    result = stub.run()
    assert result.returncode == 0, result.stderr
    calls = stub.calls()
    assert not any(re.search(r"monitoring (channels|uptime|policies) create", c) for c in calls)
    updates = [c for c in calls if "monitoring policies update" in c]
    assert len(updates) == len(POLICY_FILES)
    assert all(re.search(r"policies update projects/stub/alertPolicies/\d+ ", c) for c in updates)
    assert sum("monitoring uptime update shelfwright-health-abc123" in c for c in calls) == 1


@needs_bash
def test_apply_refuses_when_two_policies_share_a_key(stub):
    stub.seed_policies(
        [("projects/stub/alertPolicies/1", "run-memory"), ("projects/stub/alertPolicies/2", "run-memory")]
    )
    result = stub.run()
    assert result.returncode != 0
    assert "policy_key=run-memory" in result.stderr
    # Refused during planning: nothing at all was created or updated, not even the channel.
    assert [c for c in stub.mutating_calls() if "services enable" not in c] == []


@needs_bash
@pytest.mark.parametrize("email", [None, "not-an-address", "a@b.org,c@d.org", "two@@example.org"])
def test_apply_needs_one_plausible_address_before_touching_anything(stub, email):
    result = stub.run(email=email)
    assert result.returncode != 0
    assert "ALERT_EMAIL" in result.stderr
    assert stub.mutating_calls() == []


@needs_bash
def test_apply_aborts_when_a_lookup_fails_instead_of_assuming_nothing_exists(stub):
    # "Could not list" must never be read as "nothing exists": that would duplicate everything.
    gcloud = stub.dir / "gcloud"
    fail_lists = 'case "${args}" in *" list "* | *" list-configs "*) exit 1 ;; esac'
    marker = 'args=" $* "'
    failing = STUB_GCLOUD.replace(marker, f"{marker}\n{fail_lists}")
    assert failing != STUB_GCLOUD
    gcloud.write_bytes(failing.encode("utf-8"))
    result = stub.run()
    assert result.returncode != 0
    assert not any(re.search(r"monitoring (channels|uptime|policies) (create|update)", c) for c in stub.calls())


def test_no_infra_script_or_policy_hardcodes_an_alert_address():
    text = SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"[\w.+-]+@(?!example\.)[\w-]+\.[a-z]{2,}", text), "ALERT_EMAIL must come from the operator"
