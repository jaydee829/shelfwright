# Runbook: monitoring and alerts (GH #114, ADR-067)

Operator-run. One email channel, one uptime check, four log-based metrics, fifteen alert
policies. Everything is defined in the repo and applied by `infra/10-monitoring.sh`; nothing
is configured by hand in the console.

- Policies: `infra/monitoring/policies/<key>.json` (one file per alert; `<key>` is also the
  policy's `policy_key` label and the anchor of its section below).
- Log-based metrics: `infra/monitoring/log-metrics/<name>.yaml` (GH #193, ADR-089; GH #322,
  ADR-107; the metric's name is the file name). They are applied before the policies, because a PromQL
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
| `tasks-queue-depth` | a queue holds > 500 tasks for 15 min | `cloudtasks.googleapis.com/queue/depth` (GAUGE INT64, `cloud_tasks_queue`) | The largest import so far was ~330 books. 500 waiting is either a stuck queue or roughly $10 of queued LLM spend - worth an email either way. An import's new series wait here too, one task each for one to two hours (GH #300): about 116 for 330 books, so an import of about 370 new books reaches 500 (counting tasks that are not due yet, which the metric is assumed to do). | M-C |
| `tasks-attempt-failures` | > 20 non-`ok` task attempts in 10 min on one queue | `cloudtasks.googleapis.com/queue/task_attempt_count` (DELTA INT64, label `response_code`) | A book the scouts cannot enrich fails 8 times by design, so two at once (16) stay under; a retry storm passes 20 within minutes, and each deep-enrichment retry is a paid LLM pass. Three or more hard books in the same 10 minutes will page - that is a tuning trade, not a guarantee. | M-C |
| `sql-disk` | disk utilization > 80% for 10 min | `cloudsql.googleapis.com/database/disk/utilization` (GAUGE DOUBLE, fraction) | 10 GB disk; a full disk stops writes, and PITR logs share it. 80% leaves days, not hours. | M-C |
| `sql-connections` | > 20 backends for 5 min | `cloudsql.googleapis.com/database/postgresql/num_backends` (GAUGE INT64, summed over databases) | The tier's default `max_connections` is 25 (<https://cloud.google.com/sql/docs/postgres/flags>, "tiny" row); the app is sized for 14 (2 instances x 7). | M-C |
| `sql-cpu` | CPU utilization > 90% for 15 min | `cloudsql.googleapis.com/database/cpu/utilization` (GAUGE DOUBLE, fraction) | Shared-core tier: bursts during imports are normal, a 15-minute plateau is not. | M-C |
| `gemini-search-queries-daily` | more than 500 Gemini web searches in the last 24 h | log metric `gemini_search_queries` (DELTA DISTRIBUTION, one point per `grounded_search` line valued at its `search_queries`), PromQL on `_sum` | Gemini 3 grounding is billed per search: 5,000 a month free, then $14 per 1,000 (ADR-089). 500 a day would use the month in ten days. On the grounded scouts' Interactions transport the value is the search count the API reports; on generateContent paths (rollback transport, web_identify, ADK Explorer, style/trope jobs) it is a lower bound: Google can bill searches the response does not list. | PQ-A, PQ-M, PQ-C (below) |
| `gemini-model-rerouted` | any `gemini_model_rerouted` line in the last hour | log metric `gemini_model_rerouted` (DELTA INT64, labels `requested_model`, `model_version`), PromQL | Google answering with another model is never expected: it is how the 2026-12-01 shutdown of gemini-2.5-flash went unnoticed for two weeks. | PQ-A, PQ-M, PQ-C |
| `hardcover-key-refused` | any Hardcover request answered 401 or 403 in the last hour | log metric `hardcover_request_failed` (DELTA INT64, label `kind`; one point per `scout_request_failed` line whose `source` is `HardcoverScout`), PromQL on `kind="auth_refused"` | A refused key is never expected, and the service is near idle: the expiry of 2026-12-20 wrote three refused requests in three days, so any floor above one line would have missed it. A rate limit is another `kind` and cannot fire it. | PQ-A, PQ-M, PQ-C; "The Hardcover alerts" below |
| `hardcover-fill-gave-up` | any edition fill given up in the last hour because Hardcover did not answer its last allowed run | log metric `edition_fill_gave_up` (DELTA INT64, label `reason`; one point per `edition_completion` line with `status: gave_up`), PromQL on `reason="hardcover_unavailable"` | The line is written on a fill's sixth and last run, at least 5 minutes after its first. One line always means a reader's edition was left empty, and as a rule that Hardcover answered none of the 6 runs (the rare exception is below). Its five 503s are under the floors of `run-5xx-ratio` (10) and `tasks-attempt-failures` (20). | PQ-A, PQ-M, PQ-C; "The Hardcover alerts" below |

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

### The Hardcover alerts (GH #322, ADR-107)

Hardcover is the first source for every book's details, on one API key shared by chat,
imports, edition fills and the operator tools. The key expired on 2026-12-20 and was replaced
on 2026-12-23. In between, every Hardcover request was answered 401 and the app stored what
the other sources gave. Nothing alerted.

**The lines.** Two JSON lines on stdout (`core/search_log`), each counted by one metric:

- `scout_request_failed` (WARNING), written by `APIScout._make_request` once per request that
  got no usable answer, after the HTTP retries: `source` (`HardcoverScout`), `kind`, and
  `status` when Hardcover answered with one. Kinds: `auth_refused` (401, 403), `rate_limited`
  (429 on all four tries), `server_error` (5xx), `http_error` (another status), `timeout`
  (connect or read, on all four tries), `connection` (refused, reset, DNS, TLS), `bad_body`
  (not JSON), `not_graphql` (JSON with neither `data` nor `errors`), `other`. Never the URL,
  a header, the error's text or the book asked for. Every path that asks Hardcover writes
  it: a reader adding a book, an import row, a chat lookup, an edition fill. The older text
  line (`Warning: HardcoverScout request failed: ...`) is still printed beside it.
  Only requests made through `_make_request` write the line: all of Hardcover's, and the
  Google Books search (`source: GoogleBooksScout`, not counted by the Hardcover metric).
  Open Library and the ISBN cross-check go through `_fetch_json` and write no such line.
- `edition_completion` (INFO) with `status: gave_up` and `reason: hardcover_unavailable`,
  written by the completion endpoint when a fill's last allowed run (Cloud Tasks retry count
  5, its sixth delivery) gets no answer from Hardcover (GH #304). Each earlier run that
  Hardcover did not answer wrote the same line with `status: source_unavailable`.

```promql
# hardcover-key-refused (evaluated every 5 minutes)
sum(sum_over_time(logging_googleapis_com:user_hardcover_request_failed{monitored_resource="cloud_run_revision",kind="auth_refused"}[1h])) > 0
  or sum(sum_over_time(logging_googleapis_com:user_hardcover_request_failed{monitored_resource="cloud_run_job",kind="auth_refused"}[1h])) > 0

# hardcover-fill-gave-up (evaluated every 5 minutes)
sum(sum_over_time(logging_googleapis_com:user_edition_fill_gave_up{monitored_resource="cloud_run_revision",reason="hardcover_unavailable"}[1h])) > 0
  or sum(sum_over_time(logging_googleapis_com:user_edition_fill_gave_up{monitored_resource="cloud_run_job",reason="hardcover_unavailable"}[1h])) > 0
```

**What the prod log held** (read on 2026-12-25, the 30 days before; the old text lines):

| When (UTC) | Lines | What |
|---|---|---|
| 2026-12-20 21:27 and 21:28 | 2 | 401, the expired key |
| 2026-12-22 01:28 | 1 | 401, the expired key |
| 2026-12-25 02:09 | 9 | 429, the edition sweep that ran its 35 fills at once |

No other Hardcover failure, no `Hardcover GraphQL errors` line, and 54 `edition_completion`
lines (51 `done`, 3 `empty`).

**`hardcover-key-refused` fires** on one refused request. The check runs every 5 minutes over
the last hour, so the email follows the first refused request by about 10 minutes (5 minutes
of evaluation plus the time a log line takes to reach the metric; reasoned, not measured). In
December the email would have been sent at about 21:40 UTC on 2026-12-20, three days before
the key was replaced, and again after the request of 2026-12-22. **It does not fire** on any number of
rate-limited requests (the 9 of 2026-12-25, or the hundreds a large import can produce: they
are `rate_limited`), on timeouts or server errors, or on a Google Books failure (another
`source`).

**`hardcover-fill-gave-up` fires** on one fill given up for `hardcover_unavailable`: its
sixth delivery ran and Hardcover did not answer it. A fill is redelivered 10, 20, 40, 80 and
160 s after the run before at the soonest (the queue's 10 s minimum backoff, doubling), so
its 6 runs span at least 310 s plus the runs themselves: about 6 minutes when rate-limited
(6 s a run), 10 to 15 minutes when its requests time out (46 to 92 s a run).

What the line proves is the last run only. The queue's retry count, which brings a fill to
its last run, counts every redelivery whatever failed (`api/internal.py`):

- **As a rule** all five earlier runs also ended at Hardcover, each with a
  `source_unavailable` line, and then Hardcover did not answer for 5 minutes or more.
- **Rarely** some of them failed on something else (a database restart, a deploy, a run cut
  off at the request's 300 s, and as far as is known an instance that was not up). Then
  Hardcover is only known to have failed the sixth run, which can be one rate-limited
  request: four tries in about 6 s. The alert still fires, and the edition is still empty.
  Count the fill's `source_unavailable` lines to tell the two apart (the query is in the
  alert's section below).

The 5 minutes also stand on the queue's 10 s minimum backoff: on a queue recreated without
`infra/08-cloud-tasks.sh` six deliveries pass in about 3 s.

**It does not fire** when Hardcover answers the fill's last run or any run before it:

- a rate limit that clears within 5 minutes, such as the burst of 2026-12-25 (nine requests
  refused inside one minute);
- a paced edition sweep (one fill every 30 s is about 4 Hardcover requests a minute, against
  the 60 allowed);
- an import that keeps Hardcover over its limit for less than about 4 minutes: a fill queued
  when it starts gets its sixth run 310 s later, after the import has ended and the last
  counted minute has passed.

It **can** fire during an import that keeps Hardcover over its limit for more than 5 minutes
while a fill is waiting (the import queue may dispatch up to 120 rows a minute, with two
Hardcover requests for each new work, against the 60 requests a minute Hardcover allows).
Then an edition really was left empty and the sweep is needed, which is what the alert is
for. The import's own rate-limited requests never page.

An incident of either alert stays open about 70 minutes after the last matching line: the
line is inside the 1 h window for 60 minutes, and a PromQL incident closes 10 minutes after
its condition stops being true (max(270 s, 2 x the 300 s evaluation interval); PQ-A).

**What neither alert can see:**

- **An expired key that nothing has used yet.** Both alerts read what the app's own requests
  met. On a quiet day the email follows the first refused request, not the expiry. A
  scheduled probe was not built (ADR-107).
- **A rate limit, a timeout or a Hardcover outage that only meets the fast pass** (a reader
  adding a book, an import, a chat lookup). Those requests are counted (`kind`), and the book
  is stored from the other sources, but nothing pages: on a service this quiet no count
  separates a three-day outage (3 lines) from one busy import (hundreds in minutes). It pages
  only once it makes an edition fill give up.
- **A failure Hardcover reports inside a GraphQL answer** (HTTP 200 with `errors`, or
  `data: null`). The scout reads it as "no record" and writes no `scout_request_failed`
  line. `errors` still writes the text line `Hardcover GraphQL errors: ...` (none in the 30
  days read). The December expiry was an HTTP 401, which is counted.
- **A deployment with no key.** A scout without `HARDCOVER_API_KEY` asks nothing and writes
  nothing. deploy.yml mounts the secret on the service unconditionally and a missing secret
  fails the deploy, so this needs a service or job set up another way.
- **A fill given up for another cause** (redelivered more than five times; `gave_up` with no
  reason). It is counted under an empty `reason` and not alerted on.
- **A failed Open Library request or ISBN cross-check.** Those write no
  `scout_request_failed` line at all (they do not go through `_make_request`).
- **The operator tools.** A dry run or repair started from the WSL shell writes these lines
  to that terminal, not to Cloud Logging.
- **A 2xx body of exactly `{}`**: it cannot be told from a failure already counted, so it
  writes no second line (the fill still treats it as "did not answer").
- **Anything before the metrics exist.** A log-based metric counts from its creation.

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
continue if two policies carry the same key. The two Gemini log metrics were first created
by hand on 2026-12-14 with exactly the definitions in the files, so the first scripted apply
updates them to the same values (`test_log_metric_files_converge_to_the_live_definitions`
pins this).

If apply stops at one policy (the API rejected a filter, see section 6), fix that file and
re-run: the ones already created are updated, not duplicated.

### Applying the Hardcover alerts (GH #322)

Every step that changes prod needs the owner's go-ahead. Steps 2, 3 and 5 are the apply; it
is not done until step 5 has delivered its email. Written without running any of it against
prod; the lines quoted in steps 2 and 3 are what the script prints against a stub `gcloud`
holding prod's state before this change
(`test_the_first_apply_after_the_hardcover_alerts_creates_only_the_four_new_resources`).

1. **Merge the change and let "Deploy to Cloud Run" finish.** The key alert counts a line
   only the new code writes (`scout_request_failed`). Applying before the deploy is
   harmless, but the alert then has nothing to count.
2. **Dry run**, with the address the existing channel was created with (the ops mailbox):

   ```bash
   cd ~/agentic_librarian && git pull
   ALERT_EMAIL='<the ops mailbox>' infra/10-monitoring.sh --dry-run | tee /tmp/monitoring-dry-run.txt | tail -n 1
   grep -E 'exists:|channels create|uptime create|metrics create|policies create' /tmp/monitoring-dry-run.txt
   ```

   The last line must be exactly:

   ```text
   DRY RUN: nothing was changed. Would create 2 and update 13 policies; create 2 and update 2 log metrics.
   ```

   and the `grep` must show `notification channel exists: ...`, `uptime check exists: ...`,
   `logging metrics create edition_fill_gave_up`, `logging metrics create
   hardcover_request_failed` and two `monitoring policies create` lines. It must show **no**
   `channels create` (the address does not match the existing channel: a second channel
   would be created, and every policy moved to it) and no `uptime create`. Any other count:
   stop and read the full output. The run also re-sends the 13 existing policies, the 2
   Gemini metrics and the uptime check from the repo's files, so anything changed by hand in
   the console since the last apply is put back.
3. **Apply:**

   ```bash
   ALERT_EMAIL='<the ops mailbox>' infra/10-monitoring.sh
   ```

   It ends with `Monitoring applied: 2 policies created, 13 updated; 2 log metrics created, 2 updated.`

   If it stops at `hardcover-fill-gave-up` (the first of the two new policies in file order)
   with the API saying it does not know the metric: the metric was created seconds before
   and is not visible to alerting yet. Wait and run the same command again. The wait may be
   up to about 10 minutes; that figure is not confirmed. The re-run creates only what is
   missing and updates the rest in place (its dry run then says "create 2 and update 13
   policies; create 0 and update 4 log metrics").
4. **Check what exists:**

   ```bash
   gcloud logging metrics list --project=agentic-librarian-prod --format='table(name,filter)'
   gcloud monitoring policies list --project=agentic-librarian-prod \
     --format='table(displayName,enabled,userLabels.policy_key)'
   ```

   Expect 4 metrics and 15 policies, all enabled.
5. **Send the key alert one line, end to end.** This writes one log entry to prod, under a
   log name of its own, shaped like the scout's line and on the service's resource type. It
   touches no key and nothing the app reads.

   ```bash
   gcloud logging write shelfwright-alert-test \
     '{"message":"scout_request_failed","source":"HardcoverScout","kind":"auth_refused","status":401}' \
     --payload-type=json --severity=WARNING --project=agentic-librarian-prod \
     --monitored-resource-type=cloud_run_revision \
     --monitored-resource-labels=project_id=agentic-librarian-prod,service_name=librarian-api,revision_name=alert-test,configuration_name=librarian-api,location=us-central1
   ```

   Expect the email "Hardcover refused Shelfwright's API key in the last hour" within about
   10 minutes. The incident stays open about 70 minutes after the entry and then closes by
   itself. No email after 30 minutes: the alert does not work yet. Check that the entry
   exists (`gcloud logging read 'logName:"shelfwright-alert-test"' --project=agentic-librarian-prod --freshness=1h`)
   and that the policy is enabled, and record what you saw on GH #322.

   The fill alert is checked the same way, with
   `'{"message":"edition_completion","status":"gave_up","reason":"hardcover_unavailable","work_id":"alert-test","format":"ebook"}'`
   and `--severity=INFO`; expect "A Shelfwright edition fill was given up because Hardcover
   did not answer".
6. **Put the key's expiry date in a calendar**, with a reminder a week ahead, if Hardcover's
   API page shows one for the key in use. The alert only reacts to a refused request: on a
   quiet day it speaks hours after the expiry, and only a reminder speaks before it.

**Rollback** (removes the two alerts and their metrics; the log lines stay and are harmless).
Policies first, then the metrics they read:

```bash
gcloud monitoring policies list --project=agentic-librarian-prod \
  --format='value(name,userLabels.policy_key)' | grep -E 'hardcover-(key-refused|fill-gave-up)$'
# For each of the two names printed (projects/.../alertPolicies/NUMBER):
gcloud monitoring policies delete NAME --project=agentic-librarian-prod
gcloud logging metrics delete hardcover_request_failed --project=agentic-librarian-prod
gcloud logging metrics delete edition_fill_gave_up --project=agentic-librarian-prod
```

Then remove (or revert) the two policy files and the two metric files in the repo: the
script never deletes, and the next apply would create them again. Nothing else the apply did
needs undoing.

## 3. Verify

```bash
gcloud monitoring uptime list-configs --format='table(displayName,period,timeout,httpCheck.path)'
gcloud monitoring policies list \
  --format='table(displayName,enabled,userLabels.policy_key,conditions.len())'
gcloud beta monitoring channels list --format='table(displayName,type,verificationStatus)'
gcloud logging metrics list --format='table(name,metricDescriptor.valueType,filter)'
```

Expect 1 check, 15 policies, 1 channel, and the 4 log metrics `gemini_search_queries`,
`gemini_model_rerouted`, `hardcover_request_failed` and `edition_fill_gave_up`. Then:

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

4. The Hardcover alerts have their own end-to-end check: section 2, "Applying the Hardcover
   alerts", step 5.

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
   not answering edition fills (rate limit, outage or key); also there. All
   `/internal/series-order...` with 503: the same for a new series' order question.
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
`reason: hardcover_unavailable`. Find the cause in the `scout_request_failed` lines (the
query is under `hardcover-fill-gave-up` below; `rate_limited`: over its 60 requests a minute;
`auth_refused`: the key was refused or has expired, and `hardcover-key-refused` fires).
Do NOT pause the queue for these: each fill makes no model call on such a run and
gives up after its sixth, and if an edition sweep is running
(`edition-fill-sweep-304.md`), a paused queue releases its scheduled fills together when
resumed. Fix Hardcover, then apply the sweep's report again.
503 on `/internal/series-order` (GH #300): Hardcover did not answer about a new series
(`hardcover_unavailable` in its `series_order` log line), or an operator's apply held the series table
(`series_locked`). No model is called on such a run, and each task gives up after its sixth. Five new
series due in the same ten minutes are enough for this alert (25 failed attempts); a 330-book import whose
questions meet a Hardcover outage makes about 100 every ten minutes for an hour, up to 4 HTTP tries each,
and `run-5xx-ratio` fires too. They are due one to two hours after the import, so the import itself does
not cause it. Find the cause as for the fills above. Do not pause the queue: the series stay "order matters"
and are found again (`series-order.md` section 9).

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

<a id="hardcover-key-refused"></a>
### hardcover-key-refused - Hardcover refused the API key

Hardcover answered at least one request 401 or 403 in the last hour. While the key is
refused, new books are stored from the lower-priority sources and edition fills store nothing
and give up. The expiry of 2026-12-20 went unnoticed for three days; this alert is that
signal. What it cannot see: section 1, "The Hardcover alerts".

1. **Read the lines** (last day, by kind and status; `auth_refused 401` is the key):

   ```bash
   gcloud logging read 'jsonPayload.message="scout_request_failed" AND jsonPayload.source="HardcoverScout"' \
     --project=agentic-librarian-prod --freshness=1d --limit=1000 \
     --format='value(jsonPayload.kind,jsonPayload.status)' | sort | uniq -c | sort -rn
   ```

2. **Test the key the service uses** (one request; prints only the HTTP status; the key goes
   from Secret Manager to curl through a pipe and is never shown; not run by the author):

   ```bash
   gcloud secrets versions access latest --secret=librarian-hardcover-key --project=agentic-librarian-prod \
     | sed 's/^/Authorization: Bearer /' \
     | curl -sS -o /dev/null -w '%{http_code}\n' https://api.hardcover.app/v1/graphql \
         -H 'Content-Type: application/json' -H @- -d '{"query":"{ __typename }"}'
   ```

   `200`: the key is accepted now; nothing to replace, watch whether the lines go on. `401`
   or `403`: replace it.
3. **Replace the key.** Create a new one in Hardcover's account settings (the Hardcover API
   page). Store it without a `Bearer ` prefix (the app adds it):

   ```bash
   read -rsp 'New Hardcover API key: ' K; echo
   printf '%s' "$K" | gcloud secrets versions add librarian-hardcover-key --project=agentic-librarian-prod --data-file=-
   unset K
   ```

   Cloud Run reads a `:latest` secret when an instance starts, so a running instance keeps
   the old key. Start a new revision: Actions > "Deploy to Cloud Run" > Run workflow, on
   `main`. Then repeat step 2 and expect `200`. Put the same key in the local `.env`.
4. **Afterwards.** Editions whose fill was given up during the outage are still empty
   (`hardcover-fill-gave-up` below lists them). Run the edition sweep:
   [`edition-fill-sweep-304.md`](edition-fill-sweep-304.md). Books first stored while the key
   was refused keep the other sources' details; no tool re-reads those.

<a id="hardcover-fill-gave-up"></a>
### hardcover-fill-gave-up - an edition fill gave up on Hardcover

At least one edition fill was given up on its sixth and last run because Hardcover did not
answer that run. As a rule none of its 6 runs, over 5 minutes or more, got an answer; step 1
shows the rare fill whose earlier runs failed on something else. Either way the edition the
reader chose has no details until the edition sweep is run.

1. **Which editions, how many of their runs ended at Hardcover, and why it did not answer:**

   ```bash
   gcloud logging read 'jsonPayload.message="edition_completion" AND jsonPayload.reason="hardcover_unavailable"' \
     --project=agentic-librarian-prod --freshness=1d --limit=500 \
     --format='value(timestamp,jsonPayload.work_id,jsonPayload.format,jsonPayload.status)'
   gcloud logging read 'jsonPayload.message="scout_request_failed" AND jsonPayload.source="HardcoverScout"' \
     --project=agentic-librarian-prod --freshness=1d --limit=1000 \
     --format='value(timestamp,jsonPayload.kind,jsonPayload.status)' \
     | awk -F'\t' '{print substr($1,1,13), $2, $3}' | sort | uniq -c
   ```

   The first command lists, for each fill, one `source_unavailable` line per run Hardcover
   did not answer and the `gave_up` line of its last run. Five `source_unavailable` lines
   before the `gave_up`: Hardcover failed all 6 runs. Fewer: the other deliveries failed on
   something else (look at the service's 5xx at those times, `run-5xx-ratio` step 1), and
   Hardcover is only known to have failed the last run.
   The second command counts the failed requests by hour (UTC), kind and status.
2. **By kind.** `auth_refused`: the key; go to `hardcover-key-refused`. `rate_limited`: more
   than 60 requests a minute on the shared key; look for an import draining
   (`gcloud tasks queues describe librarian-import --location us-central1`) or an operator
   tool running, and wait for it to end. `timeout`, `connection`, `server_error`: Hardcover
   itself; nothing to fix here. No failed-request line at all: the body was `{}` or the
   lines are older than the query looks.
3. **Do not pause the queue.** A given-up fill is not retried, and a fill still being
   redelivered makes no model call on such a run.
4. **When Hardcover answers again**, run the edition sweep; its dry run plans every edition
   that is still empty, the given-up ones included:
   [`edition-fill-sweep-304.md`](edition-fill-sweep-304.md).

## 6. What was not validated

This section was written before the first apply (GH #114) and lists what only an apply could
confirm. It is no longer true that nothing has been applied: `key_facts.md` records the
first apply on 2026-12-10 (1 channel, 1 uptime check, 11 policies), and the independent
review of PR #325 read the project's audit log on 2026-12-25 and found the two Gemini PromQL
policies created on 2026-12-14. The author of the GH #322 change read neither the audit log
nor the live policies, so which of the items below an apply has since confirmed is not
recorded here. Not applied as of that change: the two Hardcover metrics and policies (item
10).

Checked offline, then and since: the script passes `bash -n` and `shellcheck`; its create / update-in-place / dry-run / refuse paths ran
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
8. **The two Gemini PromQL policies (GH #193)** were created on 2026-12-14, by the audit log
   as the review of PR #325 read it on 2026-12-25 (not re-read for this text), so the API
   accepted their queries and the create-time metric-existence check passed. Before that,
   their queries had been run read-only against prod's PromQL query API on 2026-12-14 and
   parsed and evaluated (to an empty result and 0: no `grounded_search` line had reached the
   metric yet). Whether either has fired on a real event is not recorded here. `sum_over_time` was chosen by
   measurement on other DELTA metrics (section 1), not on these two.
9. **`logging metrics update --config-from-file`** with the same definition as the live
   metric is expected to be a no-op; it was not run.
10. **The two Hardcover metrics and policies (GH #322)** have not been created. Checked
    offline: each metric's filter matches the lines the real scout and the real completion
    endpoint write, and nothing else they write; each policy's label matcher names a value
    the code writes; the kinds were read from a real 401, 403, 429 and 5xx served by a local
    HTTP server through the scout's own session. Only the apply can confirm that the API
    accepts the two metrics and the two queries, that a string label extracted from a missing
    field is empty (the LogMetric reference says so; the alert does not depend on it), how
    long a new metric takes to become known to alerting, and how long a line takes to reach
    the metric. Section 2, "Applying the Hardcover alerts", step 5 checks the key alert end to
    end. A read timeout was read from a local server that accepts and never answers.
    The step 2 `curl` under `hardcover-key-refused` (`-H @-`, the `__typename` query) was
    written without running it.

## 7. Cost

- Uptime check: 6 regions x 12 per hour x 730 h is about 52,560 executions a month; the
  first 1,000,000 per project are free (<https://cloud.google.com/stackdriver/pricing>).
- Alert policies: free today. The pricing page announces charging "no sooner than
  September 1, 2027": $0.35 per month per metric condition (log-match conditions are not
  metric conditions) plus $0.50 per million points read. This set has fourteen metric
  conditions (the four PromQL conditions assumed to count as metric conditions), about
  $4.90 a month then. The search alert is evaluated hourly, not every 30 s, because each
  evaluation reads a full 24 h of points.
- The four log-based metrics are billed as Monitoring ingestion. They write at most one point
  per minute per label combination, and only in minutes with a matching line; that volume
  was not priced. The two Hardcover metrics have at most nine and two label values.
- The probes also keep one instance warm most of the time (see ADR-067 on min-instances):
  about 52,560 billed requests a month of ~100 ms each, inside the Cloud Run free tier.
