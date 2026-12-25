# Runbook: monitoring and alerts (GH #114, ADR-067)

Operator-run. One email channel, one uptime check, two log-based metrics, thirteen alert
policies. Everything is defined in the repo and applied by `infra/10-monitoring.sh`; nothing
is configured by hand in the console.

- Policies: `infra/monitoring/policies/<key>.json` (one file per alert; `<key>` is also the
  policy's `policy_key` label and the anchor of its section below).
- Log-based metrics: `infra/monitoring/log-metrics/<name>.yaml` (GH #193, ADR-089; the
  metric's name is the file name). They are applied before the policies, because a PromQL
  policy is refused when the metric it names does not exist yet.
- Rollback and restore procedures: [`rollback.md`](rollback.md).

**Where this runs:** a plain WSL shell at `~/agentic_librarian` with `gcloud` signed in as a
project owner/editor (needs `roles/monitoring.editor` or broader). No Docker, no database.

## 1. What is watched

"Source" is the Google page the metric type, labels and unit were read from on 2026-12-09.
M-C = <https://cloud.google.com/monitoring/api/metrics_gcp_c>,
M-IO = <https://cloud.google.com/monitoring/api/metrics_gcp_i_o>,
M-PZ = <https://cloud.google.com/monitoring/api/metrics_gcp_p_z>,
TS = <https://cloud.google.com/run/docs/troubleshooting>.

| Key | Fires when | Metric / log | Why this threshold | Source |
|---|---|---|---|---|
| `uptime-health` | `/health` fails from 2+ regions for 10 min | `monitoring.googleapis.com/uptime_check/check_passed` (GAUGE BOOL, `uptime_url`, label `check_id`) | One region or one slow probe is noise; two regions for two consecutive 5-minute probes is an outage. Probe timeout is 30 s so a ~17 s cold start passes. | M-IO; filter and aggregation copied from the uptime sample in <https://cloud.google.com/monitoring/alerts/policies-in-json> |
| `uptime-ssl-expiry` | certificate has < 10 days left | `monitoring.googleapis.com/uptime_check/time_until_ssl_cert_expires` (GAUGE DOUBLE, days) | The domain mapping renews automatically long before this; 10 days still leaves time to fix DNS. | M-IO, same sample |
| `run-5xx-ratio` | in a 5-min window: 5xx / all > 10% **and** 5xx count > 10 | `run.googleapis.com/request_count` (DELTA INT64, `cloud_run_revision`, label `response_code_class`) | A quiet service makes any ratio meaningless on its own (one failed request = 100%), so the count floor is AND-ed in. The enrich worker answers 503 on purpose to ask Cloud Tasks for a retry and gives up after 8, so one hard book can never exceed the floor of 10; `infra/08-cloud-tasks.sh` sets a 10 s minimum backoff (since GH #304), so those 8 are spread over minutes. An edition fill whose Hardcover does not answer also answers 503 on purpose, five times and then gives up (GH #304): one fill stays under the floor, an edition sweep run during a Hardcover outage passes it within minutes. | M-PZ; ratio shape from the `denominatorFilter` sample in policies-in-json |
| `run-memory` | p99 memory utilization > 90% for 5 min | `run.googleapis.com/container/memory/utilizations` (DELTA DISTRIBUTION, fraction of the limit) | The 2026-06 OOM storm (ADR-051). Four concurrent deep scouts are budgeted at ~½ GiB each in 2 GiB, so brief peaks are expected; five sustained minutes above 90% is the pre-OOM state. Tune after two weeks of data. | M-PZ |
| `run-instance-terminated` | Cloud Run logs an instance killed for memory, or a request lost to a broken instance connection | log match on the two messages quoted in TS ("...found to be using too much memory and was terminated", "The request failed because either the HTTP response was malformed or connection to the instance had an error") | There is **no** restart/crash metric for Cloud Run services (checked: M-PZ lists none), so the documented log lines are the signal. Rate-limited to one email per 30 min. | TS; log-match policy shape from <https://cloud.google.com/logging/docs/alerting/log-based-alerts> |
| `run-revision-failed` | a revision or a cold-starting instance fails to start | log match on the startup-failure messages quoted in TS, plus `MigrationMismatchError` (the ADR-058 guard's exception, raised in `db/migration_guard.py`) | The deploy job already goes red for this; the alert covers manual deploys and, more importantly, cold starts failing with no deploy in progress. | TS + our own code |
| `tasks-queue-depth` | a queue holds > 500 tasks for 15 min | `cloudtasks.googleapis.com/queue/depth` (GAUGE INT64, `cloud_tasks_queue`) | The largest import so far was ~330 books. 500 waiting is either a stuck queue or roughly $10 of queued LLM spend - worth an email either way. | M-C |
| `tasks-attempt-failures` | > 20 non-`ok` task attempts in 10 min on one queue | `cloudtasks.googleapis.com/queue/task_attempt_count` (DELTA INT64, label `response_code`) | A book the scouts cannot enrich fails 8 times by design, so two at once (16) stay under; a retry storm passes 20 within minutes, and each deep-enrichment retry is a paid LLM pass. Three or more hard books in the same 10 minutes will page - that is a tuning trade, not a guarantee. | M-C |
| `sql-disk` | disk utilization > 80% for 10 min | `cloudsql.googleapis.com/database/disk/utilization` (GAUGE DOUBLE, fraction) | 10 GB disk; a full disk stops writes, and PITR logs share it. 80% leaves days, not hours. | M-C |
| `sql-connections` | > 20 backends for 5 min | `cloudsql.googleapis.com/database/postgresql/num_backends` (GAUGE INT64, summed over databases) | The tier's default `max_connections` is 25 (<https://cloud.google.com/sql/docs/postgres/flags>, "tiny" row); the app is sized for 14 (2 instances x 7). | M-C |
| `sql-cpu` | CPU utilization > 90% for 15 min | `cloudsql.googleapis.com/database/cpu/utilization` (GAUGE DOUBLE, fraction) | Shared-core tier: bursts during imports are normal, a 15-minute plateau is not. | M-C |
| `gemini-search-queries-daily` | more than 500 Gemini web searches in the last 24 h | log metric `gemini_search_queries` (DELTA DISTRIBUTION, one point per `grounded_search` line valued at its `search_queries`), PromQL on `_sum` | Gemini 3 grounding is billed per search: 5,000 a month free, then $14 per 1,000 (ADR-089). 500 a day would use the month in ten days. On the grounded scouts' Interactions transport the value is the search count the API reports; on generateContent paths (rollback transport, web_identify, ADK Explorer, style/trope jobs) it is a lower bound: Google can bill searches the response does not list. | PQ-A, PQ-M, PQ-C (below) |
| `gemini-model-rerouted` | any `gemini_model_rerouted` line in the last hour | log metric `gemini_model_rerouted` (DELTA INT64, labels `requested_model`, `model_version`), PromQL | Google answering with another model is never expected: it is how the 2026-12-01 shutdown of gemini-2.5-flash went unnoticed for two weeks. | PQ-A, PQ-M, PQ-C |

### PromQL on the two log-based metrics (GH #193)

Docs read on 2026-12-14:
PQ-A = <https://docs.cloud.google.com/monitoring/promql/create-promql-alerts> (the
`conditionPrometheusQueryLanguage` fields; one condition per PromQL policy; incidents ignore
`autoClose` and close after max(270 s, 2 x evaluation interval)),
PQ-L = <https://docs.cloud.google.com/monitoring/alerts/using-promql> ("You can only alert on
the most recent 25 hours of data" for custom and user-defined log-based metrics; `rate`
ranges at least as long as the evaluation interval),
PQ-M = <https://docs.cloud.google.com/monitoring/promql/promql-mapping> (name mapping: first
`/` to `:`, the rest to `_`, so `logging.googleapis.com/user/X` is
`logging_googleapis_com:user_X`; a distribution is queried through `_sum`, `_count` or
`_bucket`; log-based metrics map to several resource types and need a `monitored_resource`
matcher),
PQ-C = <https://docs.cloud.google.com/stackdriver/docs/managed-prometheus/promql-differences>
("Monarch counter samples are stored with a time range"; interpolation and extrapolation in
`rate`/`increase` differ from Prometheus),
API = <https://docs.cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.alertPolicies>
(`evaluationInterval` "must be a positive multiple of 30 seconds"; `duration` defaults to 0).

The docs do not say which function sums a DELTA metric over a window, so it was measured
read-only against prod's PromQL query API on 2026-12-14, over the same 24 h, against the v3
API's `ALIGN_SUM` as ground truth:

| Metric (DELTA) | `sum_over_time(...[24h])` | `increase(...[24h])` | v3 ALIGN_SUM / ALIGN_DELTA |
|---|---|---|---|
| `run.googleapis.com/request_count` | 2030 | 2264 | 2030 |
| `run.googleapis.com/request_latencies` `_count` (DISTRIBUTION) | 2030 | 2264 | 2030 |
| `run.googleapis.com/request_latencies` `_sum` | 205,909 | 207,042 | 2030 x mean 101.43 = 205,909 |
| `cloudtasks.googleapis.com/queue/task_attempt_count` | 42 | 42 | 42 |

So the policies use **`sum_over_time`**, which is exact on DELTA points; `increase`
extrapolates to the window edges and over-counted by up to 11%. The same session showed:

- a selector without `monitored_resource` is refused ("must specify a label matcher on the
  'monitored_resource' label because multiple monitored resource types [cloud_run_job
  cloud_run_revision] are possible");
- a regex matcher (`monitored_resource=~"a|b"`) is refused ("must specify an exact
  monitored resource name");

so each query sums the two resources separately. In the search alert each side ends in
`or vector(0)`, because a sum over a resource with no points is empty and an empty side would
empty the whole `+`. The reroute alert keeps `requested_model` and `model_version` as labels,
so the incident names them.

```promql
# gemini-search-queries-daily (evaluated every hour; a 24 h total needs no faster check)
(sum(sum_over_time(logging_googleapis_com:user_gemini_search_queries_sum{monitored_resource="cloud_run_revision"}[24h])) or vector(0))
  + (sum(sum_over_time(logging_googleapis_com:user_gemini_search_queries_sum{monitored_resource="cloud_run_job"}[24h])) or vector(0)) > 500

# gemini-model-rerouted (evaluated every 5 minutes)
sum by (requested_model, model_version) (sum_over_time(logging_googleapis_com:user_gemini_model_rerouted{monitored_resource="cloud_run_revision"}[1h])) > 0
  or sum by (requested_model, model_version) (sum_over_time(logging_googleapis_com:user_gemini_model_rerouted{monitored_resource="cloud_run_job"}[1h])) > 0
```

The 24 h window stays inside the 25 h limit for log-based metrics (PQ-L).

Not built, and why:

- **Oldest-task age**: Cloud Tasks publishes four metrics (`api/request_count`,
  `queue/depth`, `queue/task_attempt_count`, `queue/task_attempt_delays`); none is the age of
  the oldest task. Depth for 15 minutes is the stand-in.
- **`/health/db` probing**: it needs a Firebase user token, which an uptime check cannot
  mint. Database trouble shows up through the three `sql-*` alerts and through 5xx.

## 2. Apply

```bash
cd ~/agentic_librarian && git pull

# 1. Offline look at exactly what will be sent (no gcloud, no account needed).
infra/10-monitoring.sh --render-only | less

# 2. Read-only plan against the project: lists what exists, prints every command it WOULD
#    run and the rendered policies. Changes nothing (not even your gcloud config).
ALERT_EMAIL='you@example.com' infra/10-monitoring.sh --dry-run

# 3. Apply.
ALERT_EMAIL='you@example.com' infra/10-monitoring.sh
```

`ALERT_EMAIL` is prompted for if unset. It is stored only in the notification channel, never
in the repo. Use an inbox you actually read on your phone.

Re-running is safe and is how changes are rolled out: the script finds the channel by
address, the uptime check by its display name `shelfwright-health`, each log metric by its
name and each policy by its `policy_key` label, then **updates in place**. It refuses to
continue if two policies carry the same key. The two log metrics were first created by hand
on 2026-12-14 with exactly the definitions in the files, so the first scripted apply updates
them to the same values (`test_log_metric_files_converge_to_the_live_definitions` pins this).

If apply stops at one policy (the API rejected a filter, see section 6), fix that file and
re-run: the ones already created are updated, not duplicated.

## 3. Verify

```bash
gcloud monitoring uptime list-configs --format='table(displayName,period,timeout,httpCheck.path)'
gcloud monitoring policies list \
  --format='table(displayName,enabled,userLabels.policy_key,conditions.len())'
gcloud beta monitoring channels list --format='table(displayName,type,verificationStatus)'
gcloud logging metrics list --format='table(name,metricDescriptor.valueType,filter)'
```

Expect 1 check, 13 policies, 1 channel, and the 2 log metrics `gemini_search_queries` and
`gemini_model_rerouted`. Then:

1. Console > Monitoring > Uptime checks > `shelfwright-health`: all regions green within
   ~10 minutes.
2. Console > Monitoring > Alerting > Edit notification channels > the email channel >
   **Send test notification** (there is no gcloud command for this). Confirm it arrives and
   is not in spam.
3. Check the two log-match filters against history (read-only). Any past failed deploy or
   OOM should be listed; an empty result on a project that has had failures means the
   filter needs adjusting (section 6):

   ```bash
   gcloud logging read "$(python3 -c "import json;print(json.load(open('infra/monitoring/policies/run-revision-failed.json'))['conditions'][0]['conditionMatchedLog']['filter'].replace('\${SERVICE}','librarian-api'))")" \
     --freshness=30d --limit=5 --format='value(timestamp,logName,textPayload,protoPayload.status.message)'
   ```

## 4. Change, silence, remove

- **Change a threshold**: edit the JSON file, PR it, then re-run the script (section 2).
  `test/unit/test_monitoring_wiring.py` checks the structure.
- **Silence one alert** during planned work: Console > Alerting > the policy > **Snooze**.
  Do not disable it in the console - the next apply re-enables it (the file says
  `"enabled": true`).
- **Add an alert**: add `infra/monitoring/policies/<new-key>.json` with
  `userLabels.policy_key` equal to the file name, an `<a id="<new-key>"></a>` section below,
  and the key in the test's `EXPECTED_POLICY_KEYS`.
- **Add a log-based metric**: add `infra/monitoring/log-metrics/<name>.yaml` (a `LogMetric`
  without `name`) and its definition in the test's `EXPECTED_LOG_METRICS`. Query it from a
  PromQL policy as `logging_googleapis_com:user_<name>` (plus `_sum`/`_count` for a
  distribution), one exact `monitored_resource` per resource its filter admits.
- **Remove one**: delete the file **and** the policy
  (`gcloud monitoring policies list --format='value(name,userLabels.policy_key)'`, then
  `gcloud monitoring policies delete NAME`). The script never deletes.
- **Move the uptime check to another host**: delete the check and re-run; `uptime update`
  cannot change host or protocol.

## 5. When an alert arrives

<a id="uptime-health"></a>
### uptime-health - site down

1. `curl -sS -m 30 -o /dev/null -w '%{http_code}\n' https://shelfwright.app/health`
2. Did a deploy just finish? Actions > "Deploy to Cloud Run". If the newest revision is
   the problem: [`rollback.md`](rollback.md) section 2.
3. No deploy: `gcloud run services describe librarian-api --region us-central1` (Ready
   condition), then logs:
   `gcloud logging read 'resource.type="cloud_run_revision" AND severity>=ERROR' --freshness=30m --limit=30`.
   A `run-revision-failed` email at the same time means cold starts are failing.
4. Still unexplained: <https://status.cloud.google.com> (us-central1, Cloud Run, Cloud SQL).

<a id="uptime-ssl-expiry"></a>
### uptime-ssl-expiry - certificate not renewing

`gcloud beta run domain-mappings describe --domain shelfwright.app --region us-central1` and
check the `CertificateProvisioned` condition; compare the DNS records it lists with the
registrar's (`docs/runbooks/shelfwright-launch.md`).

<a id="run-5xx-ratio"></a>
### run-5xx-ratio - errors on live traffic

1. Which route? `gcloud logging read 'resource.type="cloud_run_revision" AND httpRequest.status>=500' --freshness=30m --limit=30 --format='value(timestamp,httpRequest.status,httpRequest.requestUrl)'`
2. All `/internal/enrich...` with 503: an enrichment retry storm, not a user-facing outage.
   See `tasks-attempt-failures`. All `/internal/complete-edition...` with 503: Hardcover is
   not answering edition fills (rate limit, outage or key); also there.
3. User routes right after a deploy: roll back ([`rollback.md`](rollback.md) section 2).
4. Together with `sql-connections` or `sql-cpu`: the database is the cause; start there.

<a id="run-memory"></a>
### run-memory - close to the memory limit

Check what is running: Console > Cloud Tasks > `librarian-enrich` (in-flight count). If a
large import is draining, lower concurrency until it finishes:
`gcloud tasks queues update librarian-enrich --location us-central1 --max-concurrent-dispatches=2`,
and restore `4` afterwards (or re-run `infra/08-cloud-tasks.sh`, which converges it).
Never lower the service's `containerConcurrency` (ADR-051).

<a id="run-instance-terminated"></a>
### run-instance-terminated - an instance was killed

Same first step as `run-memory`. In-flight requests on that instance failed; Cloud Tasks
retries its own. If it repeats without enrichment load, read the instance's last log lines
before the kill for the route that was running.

<a id="run-revision-failed"></a>
### run-revision-failed - a revision or instance did not start

- Log contains `MigrationMismatchError`: the schema is behind the code. Traffic is still on
  the previous revision. Run the migration (`lift1-multi-user-rollout.md`), then re-run the
  deploy workflow.
- During a deploy, anything else: read the failed revision's logs; nothing is serving from
  it. See [`rollback.md`](rollback.md#failure-points).
- **No deploy in progress**: the serving revision can no longer cold-start (database
  unreachable is tolerated by the guard, so think: a secret version disabled, a quota, the
  image deleted). The site stays up only while a warm instance survives - treat as urgent.

<a id="tasks-queue-depth"></a>
### tasks-queue-depth - backlog

`gcloud tasks queues describe librarian-enrich --location us-central1` (state must be
`RUNNING`, not `PAUSED`) and the same for `librarian-import`. A draining queue after a big
import needs no action beyond knowing what it costs. A queue that is not draining: look for
`tasks-attempt-failures`. To stop spend immediately:
`gcloud tasks queues pause librarian-enrich --location us-central1` (resume with `resume`).

<a id="tasks-attempt-failures"></a>
### tasks-attempt-failures - worker route failing

`gcloud logging read 'resource.type="cloud_run_revision" AND httpRequest.requestUrl:"/internal/"' --freshness=30m --limit=30 --format='value(timestamp,httpRequest.status,httpRequest.requestUrl)'`.
503 with `empty_deep_pass` across many works: the LLM or a metadata API is failing or out
of quota - pause the queue until it recovers. 401/403: the invoker service account or the
OIDC audience changed (`infra/08-cloud-tasks.sh`, deploy.yml `ENRICH_*`).
503 on `/internal/complete-edition` (GH #304): Hardcover did not answer an edition fill;
the fill stored nothing and its `edition_completion` log line says `source_unavailable`,
`reason: hardcover_unavailable`. Find the cause in the "HardcoverScout request failed"
lines (`429`: over its 60 requests a minute; `401`: the key was refused or has expired).
Do NOT pause the queue for these: each fill makes no model call on such a run and
gives up after its sixth, and if an edition sweep is running
(`edition-fill-sweep-304.md`), a paused queue releases its scheduled fills together when
resumed. Fix Hardcover, then apply the sweep's report again.

<a id="sql-disk"></a>
### sql-disk - disk filling

`gcloud sql instances describe librarian-sql --format='value(settings.dataDiskSizeGb,settings.storageAutoResize)'`.
Grow it (cannot be shrunk later): `gcloud sql instances patch librarian-sql --storage-size=20GB`.
Then find what grew (`SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class ORDER BY pg_total_relation_size(oid) DESC LIMIT 10;`).

<a id="sql-connections"></a>
### sql-connections - near max_connections

`SELECT usename, application_name, state, count(*) FROM pg_stat_activity GROUP BY 1,2,3 ORDER BY 4 DESC;`
through the Cloud SQL proxy. Close forgotten proxy/psql sessions first. If the app holds
them: how many instances are up (`--max-instances=2` should cap it at 14)? `idle in
transaction` rows mean a session spans an external call (ADR-059 violation) - that is a bug
to file, and restarting the revision clears it for now.

<a id="sql-cpu"></a>
### sql-cpu - database CPU saturated

`SELECT pid, now()-query_start AS runtime, state, left(query,120) FROM pg_stat_activity WHERE state<>'idle' ORDER BY runtime DESC LIMIT 10;`
A single runaway query: `SELECT pg_cancel_backend(pid);`. Sustained under normal use: the
tier is too small - a larger shared-core tier roughly doubles the database bill.

<a id="gemini-search-queries-daily"></a>
### gemini-search-queries-daily - Gemini web searches over 500 in 24 hours

Billing (ADR-089): on Gemini 3 models the free allowance is **5,000 searches a month**,
shared by every Gemini 3 model on the account, then **$14 per 1,000**. Google caps paid
searches at **1,500 per day per model per project**. For the grounded scouts' Interactions
transport the metric is the search count the API reports; for generateContent paths it is a
lower bound: Google can bill searches the response does not list.

1. **Month to date.** Console > Billing > Reports. Set the time range to the current month,
   filter Services = **Gemini API**, and group by **SKU**. "Generate content search query
   gemini 3 free" counts the free searches used; the matching "... paid" SKU counts the
   billed ones. Billing data is not real time, so the metric is the faster signal.
2. **Who ran them** (last 24 h, by caller and resource):

   ```bash
   gcloud logging read 'jsonPayload.message="grounded_search"' --freshness=1d \
     --format='value(jsonPayload.caller,resource.type,jsonPayload.search_queries)' \
     | awk -F'\t' '{n[$1" "$2]+=$3} END {for (k in n) print n[k], k}' | sort -rn
   ```

   `cloud_run_job` rows are the scheduled style/trope jobs; `cloud_run_revision` rows are the
   service (enrichment scouts, web identify, the Explorer in chat).
3. **Why.** A bulk import draining `librarian-enrich` (see `tasks-queue-depth`) or a re-scout
   run is expected spend; check it fits the month. A steady rise with no import is a loop or
   a retry storm (see `tasks-attempt-failures`).
4. **To stop spend now:** pause the enrich queue
   (`gcloud tasks queues pause librarian-enrich --location us-central1`) and the scheduled
   Gemini jobs (`gcloud scheduler jobs pause NAME --location us-central1` for
   `style-rescout-apply-daily`, `style-thin-sweep-weekly`,
   `style-vocab-discriminator-daily`, `trope-vocab-discriminator-daily`). Resume each with
   `resume`.

The threshold is a rate alarm, not a budget: it fires on any day above 500, even when the
month has room. Change it in the JSON file if the normal daily pace moves.

<a id="gemini-model-rerouted"></a>
### gemini-model-rerouted - Google answered with a different model

On 2026-12-01 Google shut down `gemini-2.5-flash` and silently answered our calls with
`gemini-3.5-flash-lite`; nothing noticed for two weeks (ADR-089). This alert is that signal.

1. Which model, from where:

   ```bash
   gcloud logging read 'jsonPayload.message="gemini_model_rerouted"' --freshness=1d --limit=20 \
     --format='value(timestamp,jsonPayload.requested_model,jsonPayload.model_version,jsonPayload.caller)'
   ```

2. Look the requested model up on the Gemini API deprecations page
   (<https://ai.google.dev/gemini-api/docs/deprecations>).
3. Pin a model that is still served: grounded calls use `core/tiers.DEFAULT_GROUNDING_MODEL`
   (overridable with `GROUNDING_MODEL`, `EXPLORER_MODEL`, `STYLE_*_MODEL`); chat uses
   `GEMINI_MODEL`, set in deploy.yml. Check the new model's token price (`TOKEN_PRICES`) and
   grounding billing first.

The grounded budgets count usage rows by the **requested** model name, so they keep working
during a reroute; what changes is cost and behaviour.

## 6. What was not validated

Nothing in this change has been applied to GCP. Checked offline: the script passes
`bash -n` and `shellcheck`; its create / update-in-place / dry-run / refuse paths ran
against a recording stub `gcloud`; every policy file parses and matches the documented
field names, enum values and structural rules (ratio aggregations identical, log-match
policies single-condition with a rate limit, durations in whole minutes).

Only the first real apply can confirm:

1. **Filters and metric/label names are accepted** by the Monitoring API. They were copied
   from the current reference pages, but the API is the only validator. A rejected policy
   stops the script with the API's message; fix the file and re-run.
2. **The two log-match filters actually match.** The message texts are quoted from the
   Cloud Run troubleshooting page, but which log and field carries each one is not
   documented, so the filters use bare-text search. Section 3 step 3 checks this against
   history. `MigrationMismatchError` is our own string and is certain to appear in the
   container's stderr log when the guard fires.
3. **`gcloud beta monitoring channels`**: only a beta reference page exists for
   `channels create`/`list`; if the installed gcloud has promoted it, the beta form still
   works.
4. **Output columns of the list commands** (`value(name,userLabels.policy_key)` etc.). These
   are standard gcloud projections of the API resources, but were not run. The dry-run
   exercises them read-only - run it first.
5. **`cloud_tasks_queue` response codes**: the reference shows only the example `'ok'`.
   The failure alert counts everything that is not `ok`.
6. **Threshold fit.** No production metric was read to choose these numbers. Expect to
   adjust `run-memory` and `sql-cpu` after the first weeks.
7. **The diagnostic commands in section 5** are ordinary `gcloud` / SQL, written without
   running them. Correct them here the first time one is used in anger.
8. **The two PromQL policies (GH #193)** have not been created yet. Their queries were run
   read-only against prod's PromQL query API on 2026-12-14 and parsed and evaluated (to an
   empty result and 0: no `grounded_search` line had reached the metric yet). Not yet
   seen: a real incident, the email it sends, and the create-time metric-existence check
   (both metrics exist in prod, so it should pass). `sum_over_time` was chosen by
   measurement on other DELTA metrics (section 1), not on these two.
9. **`logging metrics update --config-from-file`** with the same definition as the live
   metric is expected to be a no-op; it was not run.

## 7. Cost

- Uptime check: 6 regions x 12 per hour x 730 h is about 52,560 executions a month; the
  first 1,000,000 per project are free (<https://cloud.google.com/stackdriver/pricing>).
- Alert policies: free today. The pricing page announces charging "no sooner than
  September 1, 2027": $0.35 per month per metric condition (log-match conditions are not
  metric conditions) plus $0.50 per million points read. This set has twelve metric
  conditions (the two PromQL conditions assumed to count as metric conditions), about
  $4.20 a month then. The search alert is evaluated hourly, not every 30 s, because each
  evaluation reads a full 24 h of points.
- The two log-based metrics are billed as Monitoring ingestion. They write at most one point
  per minute per label combination, and only in minutes with a matching line; that volume
  was not priced.
- The probes also keep one instance warm most of the time (see ADR-067 on min-instances):
  about 52,560 billed requests a month of ~100 ms each, inside the Cloud Run free tier.
