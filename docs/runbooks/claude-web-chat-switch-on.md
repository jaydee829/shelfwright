# Runbook: Claude in the web chat for allow-listed accounts (GH #190 slice 7, ADR-144, ADR-148)

**Every step here is the owner's.** It spends money on his Anthropic key and changes what production's chat does.
No assistant runs, reads or pastes any of it: not the key, not the account id, not a `gcloud secrets` command.

**Not before slices S4 and S5 and the stop-and-ask change (ADR-148) are merged and deployed.** S4 stores which model
answered each message, S5 shows the label under the reply, and ADR-148 makes a Claude turn that fails before any tool
stop and ask you ("Try again" or "Answer with the standard model") instead of answering on Gemini by itself. No model
but Claude answers an allow-listed account unless the reader presses that button.

Nothing here was run when it was written: the commands are standard `gcloud`, `gh` and SQLAlchemy ones, written
without a rehearsal. Read each before running it and stop at the first output that is not what the step expects.

**Two shells.** `gcloud` and `gh` live in **WSL** (Ubuntu); every step runs there except section 3, which runs in the
**host clone's Git Bash** because it needs the repo's `.venv` (the WSL clone has none) and reaches `gcloud` through
`wsl -d Ubuntu bash -lc`. Export these in **both** shells before you start:

```bash
export REPO=jaydee829/shelfwright SERVICE=librarian-api REGION=us-central1
export PROJECT=<the project id: repo Variable GCP_PROJECT_ID>
```

## 0. What the deploy does (`deploy.yml`, slice S3)

- **Off (today):** with the repo Variable `CLAUDE_WEB_SECRETS` unset, or any value but `enabled`, the deploy's flags
  are exactly what they were before S3 (`test/unit/test_claude_web_deploy_wiring.py` renders them both ways).
- **On:** with `CLAUDE_WEB_SECRETS=enabled` the deploy adds to `--set-secrets`
  `CLAUDE_WEB_ALLOWED_USERS=librarian-claude-web-allow:latest` and
  `CLAUDE_CHAT_API_KEY=librarian-claude-chat-key:latest`. GitHub compares without regard to case, so `Enabled` or
  `ENABLED` turns it on too; a space around the word or any other word does not.
- **The preset** must be exactly `economy`, `balanced` or `best` (`core.claude_models.PRESETS`). Only then does the
  deploy add `CLAUDE_WEB_PRESET=<it>` to `--set-env-vars`. Anything else (unset, a typo, a pasted newline, a comma, a
  space, an `=`) is not passed at all, and the app uses its default, economy. The one exception is the case: the
  workflow's check ignores it, so `Best` is passed, and the app refuses it by name: every turn of a listed account
  then stops with "Claude could not be started" and only the button "Answer with the standard model" (reason `settings` in the `chat_route` line). The preset is printed in the public Actions log (the deploy
  action prints its gcloud command); it is not secret. The list and the key are never in a Variable or the log: only
  their secrets' names are.
- **Values are read when an instance starts** (`:latest` is resolved then). A new secret version reaches an instance
  started after it; a redeploy makes every instance pick it up.

## 1. The key (Anthropic Console)

1. Create a workspace of its own for Shelfwright's web chat and set the workspace's **spend limit**.
2. Create an API key in that workspace. Keep the Console tab open; the key is shown once.

## 2. The key into Secret Manager, by hand (WSL)

Never through an assistant and never as a command-line argument. `read -s` takes the pasted key without showing it or
keeping it in shell history, and `printf '%s'` passes it on as it is:

```bash
read -rs -p "Paste the key, then Enter: " KEY; echo
printf '%s' "$KEY" | gcloud secrets create librarian-claude-chat-key --replication-policy=automatic --data-file=- --project="$PROJECT"
unset KEY
```

Use `printf`, never `echo` with the key on the command line: shell history keeps it.

## 3. The allow-list into Secret Manager, never printed (host Git Bash)

**The format:** exactly `id` or `id1,id2`, each a `users.id` in its canonical form
(`xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`; upper case is read as lower). A trailing newline or CRLF, and spaces around
the whole value or an entry, are fine. A trailing, leading or doubled comma, `;`, a newline or a space as the
separator, quotes, a JSON list, braces or `urn:uuid:`, a BOM or a zero-width character **void the whole list**: one
warning in the log (a count, no id), and every turn, yours included, is an ordinary Gemini turn with no label and no
`chat_route` line (the app cannot tell you are listed).

The id comes from a read-only query piped straight into `gcloud`, so it is never on screen. In the host clone's Git
Bash (with `PROJECT` exported there too), with the Cloud SQL proxy listening on 5433 in WSL as in the user-invite
recipe:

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
whole new list as a new version (`gcloud secrets versions add librarian-claude-web-allow --data-file=- --project=...`),
ids joined by a comma and nothing else.

## 4. Access for the runtime service account (WSL)

For each of the two secrets:

```bash
for secret in librarian-claude-chat-key librarian-claude-web-allow; do
  gcloud secrets add-iam-policy-binding "$secret" --project="$PROJECT" \
    --member="serviceAccount:librarian-api-runtime@${PROJECT}.iam.gserviceaccount.com" \
    --role=roles/secretmanager.secretAccessor
done
```

## 5. Set the Variables and deploy (WSL)

```bash
gh variable set CLAUDE_WEB_SECRETS --body enabled --repo "$REPO"
# Only for a preset other than economy (exactly balanced or best, lower case):
gh variable set CLAUDE_WEB_PRESET --body balanced --repo "$REPO"
gh workflow run deploy.yml --ref main --repo "$REPO"
gh run list --workflow deploy.yml --repo "$REPO" --limit 1
gh run watch <the run id> --repo "$REPO"
```

**If a secret is missing or the runtime account cannot read it**, the deploy step fails: Cloud Run checks the account's
access at deploy time and an instance whose secret cannot be fetched does not start, so the new revision never becomes
ready and never gets traffic. The revision before keeps serving. The job's rollback step does not run (it is only for a
deploy that succeeded and then failed its smoke). Fix the secret or the binding and re-run the workflow.

Never set `ANTHROPIC_LOG` (the route refuses it: a listed account's turns stop as `unavailable` with only the button "Answer with the standard model").

## 6. Check (WSL)

Read the revision that **serves** traffic, not merely the newest one (after a rolled-back deploy they differ):

```bash
SERVING=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format json \
  | jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty')
echo "serving: ${SERVING:-<traffic split or lookup failed>}"
gcloud run revisions describe "$SERVING" --region "$REGION" --project "$PROJECT" --format json \
  | jq -r '.spec.containers[0].env[] | select(.name | startswith("CLAUDE_")) | "\(.name) \(.valueFrom.secretKeyRef.name // .value)"'
# expect: CLAUDE_WEB_ALLOWED_USERS librarian-claude-web-allow, CLAUDE_CHAT_API_KEY librarian-claude-chat-key,
# and CLAUDE_WEB_PRESET <preset> only if that Variable is one of the three names. A secret shows its name, never its value.
```

- **Health:** the run's step "Live smoke test (/health + auth enforcement)" is green.
- **One chat turn of your own**, then its `chat_route` line: one structured line per turn of an allow-listed account
  (`core/search_log.py`, ADR-148), written on stdout as JSON, so Cloud Logging holds it in `jsonPayload` with its
  severity. It names the vendor asked, why the turn had its route and how it ended; nothing about the account, you or
  the message. An account that is not on the list writes none.

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$SERVING\" AND jsonPayload.message=\"chat_route\""   --project "$PROJECT" --freshness=1h --limit=20 --format 'value(timestamp,jsonPayload.provider,jsonPayload.why,jsonPayload.outcome,jsonPayload.kind,jsonPayload.offered)'
```

  **The proof that Claude answered** is a line with `provider anthropic`, `why allow_listed`, `outcome answered`. The
  others:
  - `anthropic allow_listed stopped <kind> True`: Claude failed before any tool; you were shown the sentence and the
    buttons (only "Answer with the standard model" for `unavailable`, which a second try cannot change). `... stopped <kind> False`: it failed after a tool ran (or Claude refused); no buttons.
  - `none unavailable:<reason> stopped unavailable True`: the route could not be used at all, and why: `no_key`
    (`CLAUDE_CHAT_API_KEY` not set), `settings` (a preset or setting the route refuses), `warm_failed` (the route did
    not load), `routing_failed` (routing raised after it found you on the list).
  - `gemini chosen_standard answered`: you pressed "Answer with the standard model".
  - `... left`: you closed the page before the turn ended.
  - **No line at all** after your turn: the app did not find you on the list (an empty or voided list, or a fault before
    the list was read); the turn was an ordinary Gemini turn.

  The plain-text warnings stay, for the reason in words. The app configures no logging, so only warnings are written,
  as plain text on stderr: Cloud Logging holds them in `textPayload`, without a severity. The line for a turn that ran
  on Claude (`chat turn on claude (allow-listed)`) is INFO and is NOT written in production:

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$SERVING\" AND (textPayload:\"chat turn\" OR textPayload:\"Claude route\" OR textPayload:\"CLAUDE_WEB_ALLOWED_USERS\" OR textPayload:\"chat routing failed\")"   --project "$PROJECT" --freshness=1h --limit=20 --format 'value(timestamp,textPayload)'
```

  Any of these says why Claude was not used:
  `CLAUDE_WEB_ALLOWED_USERS has N entr... not an account id; the list is ignored` (the list's format, section 3),
  `chat turn of an allow-listed account stopped: CLAUDE_CHAT_API_KEY is not set`, `...: CLAUDE_WEB_PRESET names no
  preset`, `...: the Claude route refuses ...`, `...: the Claude route failed to load`,
  `could not load the Claude route at start-up (...)`, `could not load the Claude route on a second try (...)`,
  `chat routing failed (...); the allow-listed account's turn stops`, `chat routing failed (...); the turn runs on
  Gemini` (before the list was read).

  **On a "standard model" turn routing has already run.** When you press "Answer with the standard model" while your
  route is unavailable, the request is routed first, so the plain-text warning
  `chat turn of an allow-listed account stopped: ...` is written although the turn then answers on Gemini. Believe the
  `chat_route` line (`gemini chosen_standard answered`) for that turn, not the warning.
- **Usage rows** (read-only, through the proxy as in section 3): a count, not their contents.
  `select count(*), min(created_at), max(created_at) from usage where vendor = 'anthropic' and key_source = 'app' and created_at > now() - interval '1 hour'`
  should be above zero after your turn.
- **Instance memory:** with the list and the key set, every instance loads the Anthropic SDK and ADK's Anthropic module
  at start-up. Watch the revision's memory in the Cloud Run console (and the memory alert, `monitoring-alerts.md`)
  over the first day: production has had out-of-memory kills at 2Gi.
- **Spend:** the Anthropic workspace's usage page against its limit.

## 7. Switch off (WSL)

- **The ordinary way:** `gh variable delete CLAUDE_WEB_SECRETS --repo "$REPO"`, then run the deploy workflow. The new
  revision mounts neither secret (`--set-secrets` and `--set-env-vars` replace the whole set; gcloud's reference for
  `run deploy`: "All existing secrets will be removed first", "All existing environment variables will be removed
  first"). Every turn is Gemini's.
- **Then check the serving revision** as in section 6: no `CLAUDE_` line. If the switch-off deploy's live smoke
  failed, the job rolled traffic back to the revision before it, **which still has Claude on**: the serving revision
  then still shows the two secrets. Stop spending at once by revoking the key (below) and fix forward; or route
  traffic by hand to a revision without them (`rollback.md`, section 2).
- **The list alone, keeping the wiring:** add a version holding only a newline (a blank list: everyone on Gemini, no
  warning), then redeploy so every instance reads it:
  `printf '\n' | gcloud secrets versions add librarian-claude-web-allow --data-file=- --project="$PROJECT"`
- **At once, for a key problem:** revoke the key in the Anthropic Console. Spending stops immediately; your turns then
  stop at Claude with "Anthropic did not accept the Claude key" and the two buttons ("Answer with the standard model"
  answers on Gemini). Follow with one of the two above.
- **Never disable or destroy the `latest` version of either secret while `CLAUDE_WEB_SECRETS` is `enabled`:** a new
  instance whose secret cannot be fetched does not start, so the next cold start would take the site down. Switch off
  first, deploy, check the serving revision, then clean up.
- **After a clean-up**, the older revisions that mounted a secret you destroyed stay listed as rollback targets but
  will not start: never route traffic back to one of them.
- A traffic rollback to a revision before the switch-on (`rollback.md`, section 2) also stops it; the next deploy
  brings it back unless the Variable is gone.
