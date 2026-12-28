"""Monitoring wiring (GH #114, ADR-067; log metrics and Gemini alerts GH #193, ADR-089; the
Hardcover alerts GH #322, ADR-107).

Nothing here talks to GCP. The probes cover what can be checked offline: the alert-policy
templates have the structure the Monitoring API documents, every placeholder they use is one
`infra/10-monitoring.sh` renders, every log-based metric a policy queries is one the script
creates (from lines the app really writes), and the script's plan -> apply round trip (driven
against a recording stub `gcloud`) creates on a clean project, updates in place on a re-run,
and mutates nothing in the print modes. Whether Cloud Monitoring *accepts* a filter or metric
type is only known at apply time - see docs/runbooks/monitoring-alerts.md, "What was not
validated".
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import requests
import yaml
from urllib3.exceptions import MaxRetryError, ReadTimeoutError

from agentic_librarian.core import search_log
from agentic_librarian.scouts import errors as scout_errors
from agentic_librarian.scouts import metadata_scout as md_scout

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"
SCRIPT = INFRA / "10-monitoring.sh"
POLICY_DIR = INFRA / "monitoring" / "policies"
POLICY_FILES = sorted(POLICY_DIR.glob("*.json"))
METRIC_DIR = INFRA / "monitoring" / "log-metrics"
METRIC_FILES = sorted(METRIC_DIR.glob("*.yaml"))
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
    "gemini-search-queries-daily",
    "gemini-model-rerouted",
    "hardcover-key-refused",
    "hardcover-fill-gave-up",
}

# The two Gemini metrics as they were created by hand in prod on 2026-12-14 (`gcloud logging
# metrics describe`). The files must converge to exactly these, or the first apply would
# silently change a live metric (and a metricKind/valueType change is refused outright). The
# two Hardcover metrics (GH #322) are not in prod until the script is next applied.
_LOG_RESOURCES = 'resource.type=("cloud_run_revision" OR "cloud_run_job")'
_LOG_FILTER = _LOG_RESOURCES + ' AND jsonPayload.message="{}"'
EXPECTED_LOG_METRICS = {
    "gemini_search_queries": {
        "description": (
            "Gemini Google Search grounding: searches run per grounded call (GH #193, ADR-089). "
            # Description-only change (GH #193 Task 2b): prod keeps the old text until
            # infra/10-monitoring.sh is next applied; filter, extractors and kind are unchanged.
            "Sum = search queries: the API's reported count on the grounded scouts' Interactions"
            " transport, a lower bound on generateContent paths."
        ),
        "filter": _LOG_FILTER.format("grounded_search"),
        "valueExtractor": "EXTRACT(jsonPayload.search_queries)",
        "labelExtractors": {"caller": "EXTRACT(jsonPayload.caller)"},
        "bucketOptions": {"explicitBuckets": {"bounds": [0.5, 1.5, 2.5, 3.5, 4.5, 6.5, 10.5, 20.5]}},
        "metricDescriptor": {
            "metricKind": "DELTA",
            "valueType": "DISTRIBUTION",
            "unit": "1",
            "labels": [{"key": "caller", "valueType": "STRING"}],
        },
    },
    "gemini_model_rerouted": {
        "description": "A Gemini response named a different model from the one requested (GH #193, ADR-089).",
        "filter": _LOG_FILTER.format("gemini_model_rerouted"),
        "labelExtractors": {
            "requested_model": "EXTRACT(jsonPayload.requested_model)",
            "model_version": "EXTRACT(jsonPayload.model_version)",
        },
        "metricDescriptor": {
            "metricKind": "DELTA",
            "valueType": "INT64",
            "unit": "1",
            "labels": [
                {"key": "requested_model", "valueType": "STRING"},
                {"key": "model_version", "valueType": "STRING"},
            ],
        },
    },
    "hardcover_request_failed": {
        "description": (
            "A Hardcover request that got no usable answer, by kind of failure (GH #322, ADR-107). "
            "kind auth_refused = the key was refused (401 or 403)."
        ),
        "filter": _LOG_FILTER.format("scout_request_failed") + ' AND jsonPayload.source="HardcoverScout"',
        "labelExtractors": {"kind": "EXTRACT(jsonPayload.kind)"},
        "metricDescriptor": {
            "metricKind": "DELTA",
            "valueType": "INT64",
            "unit": "1",
            "labels": [{"key": "kind", "valueType": "STRING"}],
        },
    },
    "edition_fill_gave_up": {
        "description": (
            "An edition fill the completion endpoint gave up, by reason (GH #322, ADR-107). "
            "reason hardcover_unavailable = Hardcover did not answer the fill's last allowed run "
            "(its sixth delivery; usually none of the six); "
            "an empty reason = redelivered more than five times, whatever the cause."
        ),
        "filter": _LOG_FILTER.format("edition_completion") + ' AND jsonPayload.status="gave_up"',
        "labelExtractors": {"reason": "EXTRACT(jsonPayload.reason)"},
        "metricDescriptor": {
            "metricKind": "DELTA",
            "valueType": "INT64",
            "unit": "1",
            "labels": [{"key": "reason", "valueType": "STRING"}],
        },
    },
}
# Log-based metrics are written against the log entry's resource; the filters above admit both.
LOG_METRIC_RESOURCES = {"cloud_run_revision", "cloud_run_job"}
PROMQL_LOG_METRIC = re.compile(r"logging_googleapis_com:user_([a-z0-9_]+)")
DISTRIBUTION_SUFFIX = re.compile(r"_(sum|count|bucket)$")
# Alerts on user-defined log-based metrics may only look back 25 hours
# (https://docs.cloud.google.com/monitoring/alerts/using-promql).
LOG_METRIC_MAX_LOOKBACK_S = 25 * 3600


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

    if kinds == {"conditionPrometheusQueryLanguage"}:
        # A PromQL policy has exactly one condition, and its incidents ignore autoClose (they
        # close after max(270 s, 2 x evaluationInterval)), so a strategy here would mislead.
        assert len(conditions) == 1
        assert policy["combiner"] == "OR"
        assert "alertStrategy" not in policy
        return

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


# --- log-based metrics and the PromQL policies on them (GH #193, ADR-089) ------------------


def _metric_files() -> dict[str, dict]:
    return {p.stem: yaml.safe_load(p.read_text(encoding="utf-8")) for p in METRIC_FILES}


def _range_seconds(text: str) -> int:
    value, unit = int(text[:-1]), text[-1]
    return value * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


PROMQL_POLICY_FILES = [p for p in POLICY_FILES if "conditionPrometheusQueryLanguage" in p.read_text(encoding="utf-8")]
promql_param = pytest.mark.parametrize("path", PROMQL_POLICY_FILES, ids=lambda p: p.stem)


def _promql(path: Path) -> dict:
    (condition,) = _load(path)["conditions"]
    return condition["conditionPrometheusQueryLanguage"]


def test_log_metric_files_converge_to_the_live_definitions():
    # The Gemini metrics already exist in prod; any drift here would be applied to them.
    assert _metric_files() == EXPECTED_LOG_METRICS


def test_log_metric_files_need_no_rendering():
    for path in METRIC_FILES:
        text = path.read_text(encoding="utf-8")
        assert "${" not in text and "@" not in text, path.name
        assert "name" not in yaml.safe_load(text), "the name comes from the file name, as for policies"


def test_log_metric_labels_are_declared_and_extracted_alike():
    for stem, metric in _metric_files().items():
        declared = {label["key"] for label in metric["metricDescriptor"]["labels"]}
        assert declared == set(metric["labelExtractors"]), stem
        is_distribution = metric["metricDescriptor"]["valueType"] == "DISTRIBUTION"
        assert ("valueExtractor" in metric) == is_distribution == ("bucketOptions" in metric), stem


_FIELD_EQUALS = re.compile(r'jsonPayload\.(\w+)="([^"]*)"')


def _filter_fields(log_filter: str) -> dict[str, str]:
    """The `jsonPayload.<field>="<value>"` clauses of a metric's filter. Every filter here is the
    resource clause AND-ed with such clauses; anything else fails, so a filter this test cannot
    evaluate is never passed as matching."""
    resource, *clauses = log_filter.split(" AND ")
    assert resource == _LOG_RESOURCES, log_filter
    fields: dict[str, str] = {}
    for clause in clauses:
        match = _FIELD_EQUALS.fullmatch(clause)
        assert match, f"a clause this test cannot evaluate: {clause}"
        fields[match.group(1)] = match.group(2)
    assert "message" in fields, log_filter
    return fields


def _counted(metric: dict, lines: list[dict]) -> list[dict]:
    """The lines a metric's filter matches."""
    wanted = _filter_fields(metric["filter"])
    return [line for line in lines if all(line.get(field) == value for field, value in wanted.items())]


def _label_fields(metric: dict) -> dict[str, str]:
    """Label -> the jsonPayload field it is extracted from."""
    fields = {}
    for label, extractor in metric["labelExtractors"].items():
        (fields[label],) = re.findall(r"^EXTRACT\(jsonPayload\.(\w+)\)$", extractor)
    return fields


class _Refused:
    """An HTTP answer with a status, as far as `APIScout._make_request` reads one."""

    def __init__(self, status: int):
        self.status_code = status

    def raise_for_status(self) -> None:
        raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


# What `requests` raises once the session's retries are spent on 429 answers (the text of the
# 2026-12-25 log lines; test_scout_request_log.py gets the same from a real server).
_RATE_LIMITED = requests.exceptions.RetryError(
    "HTTPSConnectionPool(host='api.hardcover.app', port=443): Max retries exceeded with url: /v1/graphql "
    "(Caused by ResponseError('too many 429 error responses'))"
)
# A read timeout on every try: `requests` raises it as a ConnectionError around urllib3's
# MaxRetryError, never as a ReadTimeout (test_scout_request_log.py gets it from a real server).
_TIMED_OUT = requests.exceptions.ConnectionError(
    MaxRetryError(None, "/v1/graphql", ReadTimeoutError(None, "/v1/graphql", "Read timed out. (read timeout=10)"))
)


def _fail_a_request(scout: md_scout.APIScout, outcome: object, monkeypatch) -> None:
    """One request of the real scout, failed at its HTTP session."""

    def _request(method, url, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(scout._session, "request", _request)
    if isinstance(scout, md_scout.HardcoverScout):
        with pytest.raises(scout_errors.SourceUnavailableError):
            scout.search("Cinder", "Marissa Meyer")
    else:
        assert scout.search("Cinder", "Marissa Meyer") == {}


def _json_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


@pytest.fixture
def hardcover_lines(capsys, monkeypatch):
    """Writes the lines the Hardcover metrics count by driving the code that writes them: the
    real scouts down to their HTTP session, and the real completion endpoint. Returns a
    function that runs one named case and gives back the JSON lines it wrote."""
    from fastapi.testclient import TestClient

    from agentic_librarian.api import internal
    from agentic_librarian.api.main import app

    monkeypatch.setattr(internal, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(internal.budgets, "enrichment_allowed", lambda user_id: (True, ""))
    client = TestClient(app)

    def fill(result: str, retry_count: int) -> None:
        monkeypatch.setattr(internal.two_phase, "complete_edition", lambda work_id, fmt: result)
        client.post(
            "/internal/complete-edition/00000000-0000-0000-0000-000000000001?format=audiobook",
            headers={"Authorization": "Bearer x", "X-CloudTasks-TaskRetryCount": str(retry_count)},
        )

    last_run = internal.EDITION_FILL_GIVE_UP_AFTER_RETRIES
    cases = {
        "hardcover_key_refused": lambda: _fail_a_request(
            md_scout.HardcoverScout(api_key="k"), _Refused(401), monkeypatch
        ),
        "hardcover_rate_limited": lambda: _fail_a_request(
            md_scout.HardcoverScout(api_key="k"), _RATE_LIMITED, monkeypatch
        ),
        "hardcover_timed_out": lambda: _fail_a_request(md_scout.HardcoverScout(api_key="k"), _TIMED_OUT, monkeypatch),
        "google_books_key_refused": lambda: _fail_a_request(
            md_scout.GoogleBooksScout(api_key="k"), _Refused(401), monkeypatch
        ),
        "fill_done": lambda: fill("done", 0),
        "fill_waits_for_hardcover": lambda: fill(internal.two_phase.SOURCE_UNAVAILABLE, last_run - 1),
        "fill_gave_up_on_hardcover": lambda: fill(internal.two_phase.SOURCE_UNAVAILABLE, last_run),
        "fill_gave_up_redelivered": lambda: fill("done", last_run + 1),
    }

    def write(*names: str) -> list[dict]:
        capsys.readouterr()
        for name in names:
            cases[name]()
        return _json_lines(capsys)

    write.cases = tuple(cases)
    return write


def test_log_metrics_match_the_lines_the_app_actually_writes(capsys, hardcover_lines):
    # A renamed message or field in the code would leave the metric (and its alert) silently at
    # zero; drive the real writers and check every filter and extractor against their lines.
    lines = hardcover_lines(*hardcover_lines.cases)
    search_log.log_grounded_search(
        requested_model="gemini-3.5-flash-lite",
        model_version="gemini-3.5-flash-lite",
        search_queries=3,
        grounding_record="present",
        caller="grounded_llm.generate",
    )
    search_log.warn_if_rerouted(
        "gemini-2.5-flash", type("Response", (), {"model_version": "gemini-3.5-flash-lite"})(), "grounded_llm.generate"
    )
    lines += _json_lines(capsys)
    assert {line["message"] for line in lines} == {
        search_log.GROUNDED_SEARCH,
        search_log.MODEL_REROUTED,
        search_log.SCOUT_REQUEST_FAILED,
        search_log.EDITION_COMPLETION,
    }

    for stem, metric in _metric_files().items():
        counted = _counted(metric, lines)
        assert counted, f"{stem} counts a line nothing writes"
        resources = set(re.findall(r'"(cloud_run_[a-z_]+)"', metric["filter"]))
        assert resources == LOG_METRIC_RESOURCES, stem
        extractors = [metric.get("valueExtractor", ""), *metric["labelExtractors"].values()]
        for field in re.findall(r"EXTRACT\(jsonPayload\.(\w+)\)", " ".join(extractors)):
            assert any(field in line for line in counted), f"{stem} extracts {field}, which no counted line carries"
    (grounded,) = [line for line in lines if line["message"] == search_log.GROUNDED_SEARCH]
    assert isinstance(grounded["search_queries"], int)


def test_the_hardcover_metrics_count_exactly_the_lines_they_are_named_for(hardcover_lines):
    metrics = _metric_files()
    lines = hardcover_lines(*hardcover_lines.cases)

    failed = _counted(metrics["hardcover_request_failed"], lines)
    # Three failed Hardcover requests; not the Google Books one, not a fill's own line.
    assert [(line["source"], line["kind"]) for line in failed] == [
        ("HardcoverScout", md_scout.AUTH_REFUSED),
        ("HardcoverScout", md_scout.RATE_LIMITED),
        ("HardcoverScout", md_scout.TIMEOUT),
    ]
    gave_up = _counted(metrics["edition_fill_gave_up"], lines)
    # Not the fill that is still being redelivered (its 503s are the queue's business).
    assert [(line["status"], line.get("reason")) for line in gave_up] == [
        ("gave_up", "hardcover_unavailable"),
        ("gave_up", None),
    ]


@promql_param
def test_promql_condition_stays_within_the_documented_limits(path):
    promql = _promql(path)
    # No migration-only fields, and never disableMetricValidation: the create-time check that
    # the metric exists is what catches a misspelled metric name.
    assert set(promql) <= {"query", "duration", "evaluationInterval", "labels"}
    assert promql["query"].strip()
    assert _seconds(promql["duration"]) >= 0
    interval = _seconds(promql["evaluationInterval"])
    assert interval > 0 and interval % 30 == 0
    ranges = [_range_seconds(r) for r in re.findall(r"\[(\d+[smhd])\]", promql["query"])]
    assert ranges
    for lookback in ranges:
        # Shorter than the interval would skip data between evaluations.
        assert interval <= lookback <= LOG_METRIC_MAX_LOOKBACK_S


@promql_param
def test_promql_queries_only_log_metrics_the_script_creates_on_every_resource(path):
    query = _promql(path)["query"]
    metrics = _metric_files()
    selectors = re.findall(r"logging_googleapis_com:user_([a-z0-9_]+)\{([^}]*)\}", query)
    assert selectors and len(selectors) == len(PROMQL_LOG_METRIC.findall(query)), "every selector needs matchers"
    resources_by_metric: dict[str, set[str]] = {}
    for name, matchers in selectors:
        base = name if name in metrics else DISTRIBUTION_SUFFIX.sub("", name)
        assert base in metrics, f"{name} is not a metric infra/monitoring/log-metrics creates"
        is_distribution = metrics[base]["metricDescriptor"]["valueType"] == "DISTRIBUTION"
        # A distribution is only queryable through _sum/_count/_bucket; a counter has no suffix.
        assert (name != base) == is_distribution, name
        # Cloud Monitoring refuses a log-based metric selector without an EXACT
        # monitored_resource matcher (checked against the prod query API on 2026-12-14).
        (resource,) = re.findall(r'monitored_resource="([a-z_]+)"', matchers)
        assert "monitored_resource=~" not in matchers
        resources_by_metric.setdefault(name, set()).add(resource)
    for name, resources in resources_by_metric.items():
        assert resources == LOG_METRIC_RESOURCES, f"{name}: a resource the metric is written on is not alerted on"


@promql_param
def test_promql_sums_delta_points_instead_of_extrapolating(path):
    # On DELTA metrics sum_over_time() equals the v3 API's ALIGN_SUM; increase() extrapolated to
    # the window edges and over-counted by ~11% on prod request_count (runbook section 1).
    query = _promql(path)["query"]
    assert "sum_over_time(" in query
    assert "increase(" not in query and "rate(" not in query


def test_search_alert_counts_both_resources_and_documents_the_billing():
    policy = _load(POLICY_DIR / "gemini-search-queries-daily.json")
    query = _promql(POLICY_DIR / "gemini-search-queries-daily.json")["query"]
    assert re.search(r"\[24h\]\)\) or vector\(0\)\) > 500$", query)
    # Without `or vector(0)` one resource with no searches would empty the whole sum.
    assert query.count("or vector(0)") == 2
    content = policy["documentation"]["content"]
    for fact in (
        "5,000 searches a month",
        "$14 per 1,000",
        "1,500 per day per model per project",
        "Billing > Reports",
        "Gemini API",
        "group by SKU",
        '"Generate content search query gemini 3 free"',
        "paid",
    ):
        assert fact in content, fact


def test_reroute_alert_fires_on_any_line_and_names_real_pins():
    query = _promql(POLICY_DIR / "gemini-model-rerouted.json")["query"]
    assert query.count("[1h])) > 0") == 2
    assert query.count("sum by (requested_model, model_version)") == 2
    content = _load(POLICY_DIR / "gemini-model-rerouted.json")["documentation"]["content"]
    assert "https://ai.google.dev/gemini-api/docs/deprecations" in content
    assert "2026-12-01" in content
    # The pins the email tells the operator to change must exist where it says they are.
    assert "core/tiers.DEFAULT_GROUNDING_MODEL" in content
    assert re.search(
        r"^DEFAULT_GROUNDING_MODEL = ",
        (REPO_ROOT / "src" / "agentic_librarian" / "core" / "tiers.py").read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    assert "GEMINI_MODEL (set in deploy.yml)" in content
    assert "GEMINI_MODEL=" in (REPO_ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")


# --- the Hardcover alerts (GH #322, ADR-107) -----------------------------------------------

_ANY_IN_THE_LAST_HOUR = re.compile(
    r"sum\(sum_over_time\(logging_googleapis_com:user_(?P<metric>[a-z0-9_]+)\{(?P<matchers>[^}]*)\}\[1h\]\)\) > 0"
)
HARDCOVER_POLICY_KEYS = ("hardcover-key-refused", "hardcover-fill-gave-up")


def _fires(policy_key: str, lines: list[dict]) -> bool:
    """Whether a "more than 0 in the last hour" policy is true for lines written inside one
    hour. A line counts when the metric's filter matches it and the labels extracted from it
    equal the selector's matchers; a field the line does not carry extracts as "" (the
    LogMetric reference's default for a string label). Both resources are selected by the same
    rule, so one evaluation stands for either."""
    sides = [
        _ANY_IN_THE_LAST_HOUR.fullmatch(side)
        for side in _promql(POLICY_DIR / f"{policy_key}.json")["query"].split(" or ")
    ]
    assert len(sides) == 2 and all(sides), "not the shape this test can evaluate"
    resources, wanted = set(), set()
    for side in sides:
        assert not re.search(r"=~|!=|!~", side["matchers"]), "exact matchers only"
        matchers = dict(re.findall(r'(\w+)="([^"]*)"', side["matchers"]))
        resources.add(matchers.pop("monitored_resource"))
        wanted.add(tuple(sorted(matchers.items())))
    assert resources == LOG_METRIC_RESOURCES
    (labels,) = wanted
    assert labels, "an alert on every kind of failure would page on a rate limit"
    (name,) = {side["metric"] for side in sides}
    metric = _metric_files()[name]
    fields = _label_fields(metric)
    return any(all(line.get(fields[label], "") == value for label, value in labels) for line in _counted(metric, lines))


def _kinds(lines: list[dict]) -> list[str]:
    """What each written line says happened: a failed request's kind, or a fill's status."""
    return [line.get("kind") or line["status"] for line in lines]


def test_the_key_alert_fires_on_one_refused_request_and_never_on_a_rate_limit(hardcover_lines):
    # The key's expiry of 2026-12-20 wrote three 401 lines in three days (2026-12-20 21:27 and
    # 21:28, 2026-12-22 01:28 UTC; read from the prod log), so the floor has to be one line.
    refused = hardcover_lines("hardcover_key_refused")
    assert _kinds(refused) == [md_scout.AUTH_REFUSED]
    assert _fires("hardcover-key-refused", refused)

    # The sweep of 2026-12-25 02:09 UTC: nine requests rate-limited inside one minute.
    limited = hardcover_lines(*["hardcover_rate_limited"] * 9)
    assert _kinds(limited) == [md_scout.RATE_LIMITED] * 9
    assert not _fires("hardcover-key-refused", limited)

    # A timeout, another source's refused key, and a fill given up: none is Hardcover's key.
    others = hardcover_lines("hardcover_timed_out", "google_books_key_refused", "fill_gave_up_on_hardcover")
    assert _kinds(others) == [md_scout.TIMEOUT, md_scout.AUTH_REFUSED, "gave_up"]
    assert not _fires("hardcover-key-refused", others)


def test_the_fill_alert_fires_when_a_fill_gives_up_on_hardcover_and_not_while_it_is_redelivered(hardcover_lines):
    gave_up = hardcover_lines("fill_gave_up_on_hardcover")
    assert [(line["status"], line["reason"]) for line in gave_up] == [("gave_up", "hardcover_unavailable")]
    assert _fires("hardcover-fill-gave-up", gave_up)

    # The five 503s of a fill that Hardcover then answers: nothing was lost.
    recovered = hardcover_lines(*["fill_waits_for_hardcover"] * 5, "fill_done")
    assert _kinds(recovered) == ["source_unavailable"] * 5 + ["done"]
    assert not _fires("hardcover-fill-gave-up", recovered)

    # Given up for another cause, and a failed request that is no fill at all.
    others = hardcover_lines("fill_gave_up_redelivered", "hardcover_key_refused")
    assert _kinds(others) == ["gave_up", md_scout.AUTH_REFUSED]
    assert "reason" not in others[0]
    assert not _fires("hardcover-fill-gave-up", others)


@pytest.mark.parametrize("policy_key", HARDCOVER_POLICY_KEYS)
def test_the_hardcover_alerts_look_back_one_hour_every_five_minutes(policy_key):
    promql = _promql(POLICY_DIR / f"{policy_key}.json")
    assert promql["query"].count("[1h])) > 0") == 2
    assert (promql["duration"], promql["evaluationInterval"]) == ("0s", "300s")


def test_the_hardcover_alerts_say_what_to_do_in_terms_that_exist():
    from agentic_librarian.api import internal

    (secret,) = re.findall(
        r'^export SECRET_HARDCOVER="([^"]+)"$', (INFRA / "00-config.sh").read_text(encoding="utf-8"), flags=re.MULTILINE
    )
    sweep_runbook = "docs/runbooks/edition-fill-sweep-304.md"
    assert (REPO_ROOT / sweep_runbook).is_file()
    runs = internal.EDITION_FILL_GIVE_UP_AFTER_RETRIES + 1

    refused = _load(POLICY_DIR / "hardcover-key-refused.json")
    assert refused["severity"] == "ERROR"
    for fact in (secret, "401", "403", "429", "2026-12-20", md_scout.AUTH_REFUSED, sweep_runbook):
        assert fact in refused["documentation"]["content"], fact

    gave_up = _load(POLICY_DIR / "hardcover-fill-gave-up.json")
    assert gave_up["severity"] == "WARNING"
    for fact in (f"{runs} runs", internal.EDITION_FILL_OUTAGE_REASON, "gave_up", sweep_runbook):
        assert fact in gave_up["documentation"]["content"], fact
    # The line is written on the last allowed run; the queue's retry count that brings a fill
    # there counts redeliveries for any cause (api/internal.py), so the email must not say
    # Hardcover failed all of them.
    assert "any of its" not in gave_up["documentation"]["content"]
    assert "source_unavailable" in gave_up["documentation"]["content"]

    runbook = RUNBOOK.read_text(encoding="utf-8")
    for fact in (secret, search_log.SCOUT_REQUEST_FAILED, md_scout.AUTH_REFUSED, internal.EDITION_FILL_OUTAGE_REASON):
        assert fact in runbook, fact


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
  *" metrics list "*) cat "${STUB_DIR}/metrics.tsv" 2>/dev/null || true ;;
  *" metrics create "* | *" metrics update "*)
    for a in "$@"; do
      case "${a}" in --config-from-file=*) cp "${a#--config-from-file=}" "${STUB_DIR}/sent_metrics/" ;; esac
    done
    # `logging metrics create NAME ...`: NAME is the fourth word.
    case "${args}" in *" metrics create "*) printf '%s\n' "$4" >>"${STUB_DIR}/metrics.tsv" ;; esac ;;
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
        (self.dir / "sent_metrics").mkdir()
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

    def sent_metrics(self) -> dict[str, str]:
        return {p.stem: p.read_text(encoding="utf-8") for p in (self.dir / "sent_metrics").glob("*.yaml")}

    def seed_policies(self, rows: list[tuple[str, str]]) -> None:
        (self.dir / "policies.tsv").write_text("".join(f"{n}\t{k}\n" for n, k in rows), encoding="utf-8")

    def seed_metrics(self, names: list[str]) -> None:
        (self.dir / "metrics.tsv").write_text("".join(f"{n}\n" for n in names), encoding="utf-8")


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
    assert result.stdout.count("### ") == len(POLICY_FILES) + len(METRIC_FILES)
    for path in METRIC_FILES:
        assert f"### log metric {path.stem}\n" in result.stdout
    assert "${" not in result.stdout
    assert 'resource.label.service_name=\\"librarian-api\\"' in result.stdout
    assert "logging_googleapis_com:user_gemini_search_queries_sum" in result.stdout


@needs_bash
def test_dry_run_reads_but_changes_nothing(stub):
    result = stub.run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert stub.calls(), "dry-run should look up what exists"
    assert stub.mutating_calls() == []
    assert stub.sent() == {}
    assert stub.sent_metrics() == {}
    assert result.stdout.count("WOULD RUN: gcloud monitoring policies create") == len(POLICY_FILES)
    assert result.stdout.count("WOULD RUN: gcloud logging metrics create") == len(METRIC_FILES)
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

    metric_creates = [i for i, c in enumerate(calls) if c.startswith("logging metrics create ")]
    assert len(metric_creates) == len(METRIC_FILES)
    assert not any(c.startswith("logging metrics update ") for c in calls)
    # The PromQL policies are refused at create time unless their metrics already exist.
    first_policy = min(i for i, c in enumerate(calls) if "monitoring policies create" in c)
    assert max(metric_creates) < first_policy
    assert stub.sent_metrics() == {p.stem: p.read_text(encoding="utf-8") for p in METRIC_FILES}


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
    assert not any(re.search(r"(monitoring (channels|uptime|policies)|logging metrics) create", c) for c in calls)
    updates = [c for c in calls if "monitoring policies update" in c]
    assert len(updates) == len(POLICY_FILES)
    assert all(re.search(r"policies update projects/stub/alertPolicies/\d+ ", c) for c in updates)
    assert sum("monitoring uptime update shelfwright-health-abc123" in c for c in calls) == 1
    assert sum(c.startswith("logging metrics update ") for c in calls) == len(METRIC_FILES)


@needs_bash
def test_apply_updates_the_log_metrics_already_created_by_hand(stub):
    # Prod has both metrics from 2026-12-14 (created in the console/CLI); the first scripted
    # apply must converge them, not fail on ALREADY_EXISTS halfway through.
    stub.seed_metrics(["some_other_metric", *(p.stem for p in METRIC_FILES)])
    result = stub.run()
    assert result.returncode == 0, result.stderr
    calls = stub.calls()
    assert not any(c.startswith("logging metrics create ") for c in calls)
    updated = {c.split()[3] for c in calls if c.startswith("logging metrics update ")}
    assert updated == {p.stem for p in METRIC_FILES}
    assert "some_other_metric" not in " ".join(calls), "the script only touches its own metrics"
    assert stub.sent_metrics() == {p.stem: p.read_text(encoding="utf-8") for p in METRIC_FILES}


@needs_bash
def test_the_first_apply_after_the_hardcover_alerts_creates_only_the_four_new_resources(stub):
    """Prod as it stood before GH #322: the channel, the uptime check, 13 policies and the 2
    Gemini metrics. The runbook's apply steps quote the lines checked here, so the operator
    can tell a plan that would do more (a second channel, a duplicate policy) before applying."""
    existing = sorted(EXPECTED_POLICY_KEYS - set(HARDCOVER_POLICY_KEYS))
    assert len(existing) == 13
    (stub.dir / "channels.tsv").write_bytes(f"projects/stub/notificationChannels/111\temail\t{EMAIL}\n".encode())
    (stub.dir / "uptime.tsv").write_bytes(
        b"projects/stub/uptimeCheckConfigs/shelfwright-health-abc123\tshelfwright-health\n"
    )
    stub.seed_policies([(f"projects/stub/alertPolicies/{i}", key) for i, key in enumerate(existing)])
    stub.seed_metrics(["gemini_model_rerouted", "gemini_search_queries"])
    new_metrics = ("edition_fill_gave_up", "hardcover_request_failed")

    dry = stub.run("--dry-run")
    assert dry.returncode == 0, dry.stderr
    channel = "notification channel exists: projects/stub/notificationChannels/111"
    assert channel in dry.stdout and "uptime check exists: " in dry.stdout
    assert "channels create" not in dry.stdout and "uptime create" not in dry.stdout
    for metric in new_metrics:
        assert f"WOULD RUN: gcloud logging metrics create {metric} " in dry.stdout
    assert dry.stdout.count("WOULD RUN: gcloud logging metrics create ") == 2
    assert dry.stdout.count("WOULD RUN: gcloud monitoring policies create ") == 2
    plan = "DRY RUN: nothing was changed. Would create 2 and update 13 policies; create 2 and update 2 log metrics."
    assert dry.stdout.rstrip().endswith(plan)
    assert stub.mutating_calls() == []

    applied = stub.run()
    assert applied.returncode == 0, applied.stderr
    done = "Monitoring applied: 2 policies created, 13 updated; 2 log metrics created, 2 updated."
    assert done in applied.stdout
    calls = stub.calls()
    assert {c.split()[3] for c in calls if c.startswith("logging metrics create ")} == set(new_metrics)
    assert not any("channels create" in c or "uptime create" in c for c in calls)
    created = [re.search(r"/([a-z-]+)\.json", c).group(1) for c in calls if "monitoring policies create" in c]
    # File order: the first of these is where a "metric not known yet" refusal stops the run.
    assert created == ["hardcover-fill-gave-up", "hardcover-key-refused"]
    assert sum("monitoring policies update" in c for c in calls) == 13

    runbook = RUNBOOK.read_text(encoding="utf-8")
    for quoted in (plan.removeprefix("DRY RUN: nothing was changed. "), done, "notification channel exists"):
        assert quoted in runbook, quoted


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
