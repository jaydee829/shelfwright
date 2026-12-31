# Runbook: Claude in the web chat for allow-listed accounts (GH #190 slice 7, ADR-144)

**Every step here is the owner's.** It spends money on his Anthropic key and changes what production's chat does.
No assistant runs, reads or pastes any of it: not the key, not the account id, not a `gcloud secrets` command.

**Not before slices S4 and S5 are merged and deployed.** S4 stores which model answered each message and S5 shows the
owner the label and the fallback notice. Before them, a Claude turn that falls back to Gemini does so silently, which
is what this rollout must never do.

Nothing here was run when it was written: the commands are standard `gcloud`, `gh` and SQLAlchemy ones, written
without a rehearsal. Read each before running it and stop at the first output that is not what the step expects.

```bash
export REPO=jaydee829/shelfwright SERVICE=librarian-api REGION=us-central1
export PROJECT=<the project id: repo Variable GCP_PROJECT_ID>
```

## 0. What the deploy does (`deploy.yml`, slice S3)

- **Off (today):** with the repo Variable `CLAUDE_WEB_SECRETS` unset, or any value but `enabled`, the deploy's flags
  are exactly what they were before S3 (`test/unit/test_claude_web_deploy_wiring.py` renders them both ways).
- **On:** with `CLAUDE_WEB_SECRETS=enabled` (GitHub compares it ignoring case), the deploy adds to `--set-secrets`
  `CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest` and
  `CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest`, and, only when the repo Variable `CLAUDE_WEB_PRESET` is set,
  `CLAUDE_WEB_PRESET=<its value>` to `--set-env-vars`.
- **The preset** is `economy` (the default, when the Variable is unset), `balanced` or `best`, lower case
  (`core.claude_models.PRESETS`). A name the app does not know still deploys; a listed account then gets Gemini with a
  reason ("settings") and nobody else notices. A comma or a space inside it breaks gcloud's flag parsing and fails the
  deploy (nothing is deployed). The preset is printed in the public Actions log (the deploy action prints its gcloud
  command); it is not secret. The list and the key are never in a Variable or the log: only their secrets' names are.
- **Values are read when an instance starts** (`:latest` is resolved then). A new secret version reaches an instance
  started after it; a redeploy makes every instance pick it up.

## 1. The key (Anthropic Console)

1. Create a workspace of its own for Shelfwright's web chat and set the workspace's **spend limit**.
2. Create an API key in that workspace. Keep the Console tab open; the key is shown once.

## 2. The key into Secret Manager, by hand

In your own terminal (WSL), never through an assistant and never as a command-line argument. `read -s` takes the
pasted key without showing it or keeping it in shell history; `printf '%s'` passes it on **without a trailing
newline**:

```bash
read -rs -p "Paste the key, then Enter: " KEY; echo
printf '%s' "$KEY" | gcloud secrets create librarian-claude-chat-key --replication-policy=automatic --data-file=- --project="$PROJECT"
unset KEY
```

The newline matters: unlike the allow-list, the key is used exactly as stored (`claude_chat.py` does not strip it), so
a key pasted with `--data-file=-` and Enter, Ctrl-D would carry a newline into the request header and, by reading
of the code (not tried), every Claude turn would fail and fall back to Gemini with a notice. For the same reason use `printf`, never `echo`.

## 3. The allow-list into Secret Manager, never printed

**The format:** exactly `id` or `id1,id2`, each a `users.id` in its canonical form
(`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`; upper case is read as lower). A trailing newline or CRLF, and spaces around
the whole value or an entry, are fine. A trailing, leading or doubled comma, `;`, a newline or a space as the
separator, quotes, a JSON list, braces or `urn:uuid:`, a BOM or a zero-width character **void the whole list**: one
warning in the log (a count, no id), and every turn, yours included, is Gemini with no reason shown.

The id comes from a read-only query piped straight into `gcloud`, so it is never on screen. From the host clone (Git
Bash), with the Cloud SQL proxy listening on 5433 in WSL as in the user-invite recipe:

```bash
read -r -p "Your sign-in email: " EMAIL
ID="$(
  DATABASE_URL="$(wsl -d Ubuntu bash -lc 'gcloud secrets versions access latest --secret=librarian-db-url' \
    | sed -E 's#@/#@127.0.0.1:5433/#; s#\?host=[^&]*##')" EMAIL="$EMAIL" .venv/Scripts/python - <<'PY'
import os, sys
from sqlalchemy import create_engine, text
with create_engine(os.environ["DATABASE_URL"]).connect() as conn:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    rows = conn.execute(text("select id from users where email = lower(:e)"), {"e": os.environ["EMAIL"]}).all()
if len(rows) != 1:
    sys.exit(f"expected one account, found {len(rows)}")
sys.stdout.write(str(rows[0][0]))
PY
)" && [ -n "$ID" ] \
  && printf '%s' "$ID" | wsl -d Ubuntu bash -lc "gcloud secrets create librarian-claude-web-allow --replication-policy=automatic --data-file=- --project=$PROJECT"
unset ID EMAIL
```

The `[ -n "$ID" ]` guard stops an empty or failed query from creating the secret. To add an account later, write the
whole new list as a new version (`gcloud secrets versions add librarian-claude-web-allow --data-file=-`), ids joined by
a comma and nothing else.

## 4. Access for the runtime service account

For each of the two secrets:

```bash
for secret in librarian-claude-chat-key librarian-claude-web-allow; do
  gcloud secrets add-iam-policy-binding "$secret" --project="$PROJECT" \
    --member="serviceAccount:librarian-api-runtime@${PROJECT}.iam.gserviceaccount.com" \
    --role=roles/secretmanager.secretAccessor
done
```

## 5. Set the Variables and deploy

```bash
gh variable set CLAUDE_WEB_SECRETS --body enabled --repo "$REPO"
# Only for a preset other than economy:
gh variable set CLAUDE_WEB_PRESET --body balanced --repo "$REPO"
gh workflow run deploy.yml --ref main --repo "$REPO"
gh run list --workflow deploy.yml --repo "$REPO" --limit 1
gh run watch <the run id> --repo "$REPO"
```

**If a secret is missing or the runtime account cannot read it**, the deploy step fails: Cloud Run checks the account's
access at deploy time and an instance whose secret cannot be fetched does not start, so the new revision never becomes
ready and never gets traffic. The revision before keeps serving. The job's rollback step does not run (it is only for a
deploy that succeeded and then failed its smoke). Fix the secret or the binding and re-run the workflow.

Never set `ANTHROPIC_LOG` (the route refuses to build and the turn is Gemini's).

## 6. Check

```bash
REV=$(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.latestReadyRevisionName)')
gcloud run revisions describe "$REV" --region "$REGION" --format json \
  | jq -r '.spec.containers[0].env[] | select(.name | startswith("CLAUDE_")) | "\(.name) \(.valueFrom.secretKeyRef.name // .value)"'
# expect: CLAUDE_WEB_ALLOWED_USERS librarian-claude-web-allow, CLAUDE_CHAT_API_KEY librarian-claude-chat-key,
# and CLAUDE_WEB_PRESET <preset> only if you set that Variable. A secret shows its name, never its value.
```

- **Health:** the run's step "Live smoke test (/health + auth enforcement)" is green.
- **One chat turn of your own**, then the routing lines of the revision (they name a reason and a count, never an id):

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$REV\" AND (jsonPayload.message:\"chat turn\" OR jsonPayload.message:\"Claude route\" OR jsonPayload.message:\"CLAUDE_WEB_ALLOWED_USERS\")" \
  --freshness=1h --limit=20 --format 'value(timestamp,severity,jsonPayload.message)'
```

  Expect `chat turn on claude (allow-listed)` for your turn. Any of these means Claude was not used, and why:
  `CLAUDE_WEB_ALLOWED_USERS has N entr... not an account id; the list is ignored` (the list's format, section 3),
  `...: CLAUDE_CHAT_API_KEY is not set`, `...: CLAUDE_WEB_PRESET names no preset`, `...: the Claude route refuses ...`,
  `could not load the Claude route at start-up (...)`.
- **Usage rows** (read-only, through the proxy as in section 3): a count, not their contents.
  `select count(*), min(created_at), max(created_at) from usage where vendor = 'anthropic' and key_source = 'app' and created_at > now() - interval '1 hour'`
  should be above zero after your turn.
- **Instance memory:** with the list and the key set, every instance loads the Anthropic SDK and ADK's Anthropic module
  at start-up. Watch the revision's memory in the Cloud Run console (and the memory alert, `monitoring-alerts.md`)
  over the first day: production has had out-of-memory kills at 2Gi.
- **Spend:** the Anthropic workspace's usage page against its limit.

## 7. Switch off

- **The ordinary way:** `gh variable delete CLAUDE_WEB_SECRETS --repo "$REPO"`, then run the deploy workflow. The new
  revision mounts neither secret (`--set-secrets` and `--set-env-vars` replace the whole set; gcloud's reference for
  `run deploy`: "All existing secrets will be removed first", "All existing environment variables will be removed
  first"). Every turn is Gemini's. Read back as in section 6: no `CLAUDE_` line.
- **The list alone, keeping the wiring:** add a version holding only a newline (a blank list: everyone on Gemini, no
  warning), then redeploy so every instance reads it:
  `printf '\n' | gcloud secrets versions add librarian-claude-web-allow --data-file=- --project="$PROJECT"`
- **At once, for a key problem:** revoke the key in the Anthropic Console. Spending stops immediately; your turns then
  fail at Claude and fall back to Gemini with a notice. Follow with one of the two above.
- **Never disable or destroy the `latest` version of either secret while `CLAUDE_WEB_SECRETS` is `enabled`:** a new
  instance whose secret cannot be fetched does not start, so the next cold start would take the site down. Switch off
  first, deploy, then clean up.
- A traffic rollback to a revision before the switch-on (`rollback.md`, section 2) also stops it; the next deploy
  brings it back unless the Variable is gone.
