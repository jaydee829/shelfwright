# Runbook: switching on a reader's own Claude key (GH #192 slice 6, ADR-149 to ADR-152)

**Every step here is yours, each on your own word.** It creates a key in Google Cloud KMS, changes IAM, changes what
production's chat does for every signed-in reader, and spends money on your own Anthropic key. No assistant runs any of
it: not a `gcloud` command, not `gh variable set`, not a deploy, not a look at your screen.

Nothing here was run when it was written. The commands are standard `gcloud`, `gh` and SQLAlchemy ones, written without
a rehearsal. Read each before you run it and stop at the first output that is not what the step expects.

**Two shells,** as in `claude-web-chat-switch-on.md`: `gcloud` and `gh` live in **WSL** (Ubuntu); the database reads run
in the **host clone's Git Bash**, because they need the repo's `.venv`, and reach `gcloud` through `wsl -d Ubuntu bash
-lc`. Export these in **both** shells before you start:

```bash
export REPO=jaydee829/shelfwright SERVICE=librarian-api REGION=us-central1
export PROJECT=<the project id: repo Variable GCP_PROJECT_ID>
export RING=librarian KEY=reader-keys
```

## 0. What the switch does (`deploy.yml`, slice 6)

- **Off (today):** with the repo Variable `CLAUDE_OWN_KEYS` unset, or any value but `enabled`, the deploy's flags are
  exactly what they were before slice 6 (`test/unit/test_claude_web_deploy_wiring.py` renders them both ways, with the
  Claude-web-chat Variable on and off). The service has no `CLAUDE_OWN_KEYS` and no `KMS_KEY_NAME`; Settings shows no
  key section; routing never reads a key row.
- **On:** with `CLAUDE_OWN_KEYS=enabled` the deploy adds two plain settings to `--set-env-vars`, and nothing else:
  `CLAUDE_OWN_KEYS=enabled` and
  `KMS_KEY_NAME=projects/$PROJECT/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys`. Both are printed in
  the public Actions log (the deploy action prints its gcloud command); neither is secret.
- **Which values count as on** (decided, owner, 1 Jan 2027): GitHub compares without regard to case, so `Enabled` or
  `ENABLED` turns it on too, as for `CLAUDE_WEB_SECRETS`; a space around the word, `true`, `on` or anything else does
  not. Whatever the Variable holds, the service is told only
  the literal word `enabled` or nothing, so the app's own check (surrounding spaces stripped, then exactly `enabled`)
  always agrees with the deploy. Type it in lower case.
- **No pilot (your decision 3 of 31 Dec 2026).** On is on for every account; there is no allow-list for it. Stage 4's
  allow-listed route on the app's key (`CLAUDE_WEB_SECRETS`) is independent and stays; for a reader whose own key is on,
  their key wins.

## 1. Before you start

1. **Slices 3 and 5 are merged and live, and so is this slice.** Slice 3 (PR #467, merged 1 Jan 2027) runs a turn on
   the reader's key; slice 5 (PR #471, merged 1 Jan 2027) gives the chat its words for it ("Open Settings"). This PR
   (slice 6, #472) merges last: merging it triggers a deploy with the Variable unset, whose flags are today's. What is
   left to check is that the serving image contains all three:

   ```bash
   for pr in 467 471 472; do gh pr view "$pr" --repo "$REPO" --json number,state,mergeCommit \
     --jq '"\(.number) \(.state) \(.mergeCommit.oid // "-")"'; done        # expect: MERGED and a commit for each
   SERVING=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format json \
     | jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty')
   gcloud run revisions describe "$SERVING" --region "$REGION" --project "$PROJECT" \
     --format 'value(spec.containers[0].image)'                           # the image's tag is the commit it was built from
   ```

   Then, in a clone at current main: `git merge-base --is-ancestor <each merge commit> <the image's tag> && echo live`
   for each of the three. Each must print `live`.
2. **The database is at the slice-1 migration** (`f9a0b1c2d3e4`, applied on 31 Dec 2026 with
   `own-claude-key-migration.md`). Every image since slice 1 refuses to start on an older schema, so a serving revision
   from after slice 1 is itself the proof.
3. **What the switch turns on, for whom:** every signed-in reader sees the "Your own Claude key" section in Settings
   from the moment the switched-on revision serves, and can paste a key and use it. The only gate before readers use it
   is that they have not been told (you accepted this). Sections 3 to 5 are meant to happen in one sitting, before you
   tell anyone.

## 2. O3 and O4: the KMS key and its one grant (WSL)

`infra/14-kms.sh` does both:

- enables the Cloud KMS API on the project;
- creates the key ring `librarian` in `us-central1` (a key ring or key can never be deleted, only its versions
  destroyed);
- creates the symmetric key `reader-keys` (purpose encryption, software protection, Google's default algorithm, no
  rotation period: ADR-149);
- makes ONE grant: `roles/cloudkms.cryptoKeyEncrypterDecrypter` on that key alone (not the ring, not the project) to
  `librarian-api-runtime`. Nothing else gets it.

**Running it twice is not harmless but is safe:** before creating anything it refuses if the runtime account is missing
or if the key ring already exists (so a second run stops at once and changes nothing). If a first run stops partway
(the ring made, the key or the grant not), a re-run also refuses at the ring; finish the missing command from the script
by hand instead, then read back below.

```bash
bash infra/14-kms.sh
# expect last: Created librarian/reader-keys in us-central1; librarian-api-runtime@... may encrypt and decrypt ...
#              KMS_KEY_NAME=projects/<project>/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys
```

Note that `00-config.sh`, which it sources, sets gcloud's default project for your shell.

**Read back (read-only):**

```bash
gcloud kms keys describe "$KEY" --keyring "$RING" --location "$REGION" --project "$PROJECT" \
  --format 'value(name,purpose,primary.state,primary.protectionLevel,rotationPeriod)'
# expect: the name above, ENCRYPT_DECRYPT, ENABLED, SOFTWARE, and an empty rotation period
gcloud kms keys get-iam-policy "$KEY" --keyring "$RING" --location "$REGION" --project "$PROJECT" --format json
# expect exactly one binding: roles/cloudkms.cryptoKeyEncrypterDecrypter with the one member
#   serviceAccount:librarian-api-runtime@<project>.iam.gserviceaccount.com
gcloud kms keyrings get-iam-policy "$RING" --location "$REGION" --project "$PROJECT" --format json
# expect: no bindings (the grant is on the key, not the ring)
```

## 3. O5: set the Variable and deploy (WSL)

A deploy without a code change is a manual run of the workflow, as in the other switch-on runbooks:

```bash
gh variable set CLAUDE_OWN_KEYS --body enabled --repo "$REPO"
gh workflow run deploy.yml --ref main --repo "$REPO"
gh run list --workflow deploy.yml --repo "$REPO" --limit 1
gh run watch <the run id> --repo "$REPO"
```

**Read back:**

```bash
SERVING=$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT" --format json \
  | jq -r '[.status.traffic[]? | select(.percent == 100) | .revisionName] | first // empty')
echo "serving: ${SERVING:-<traffic split or lookup failed>}"
gcloud run revisions describe "$SERVING" --region "$REGION" --project "$PROJECT" --format json \
  | jq -r '.spec.containers[0].env[] | select(.name == "CLAUDE_OWN_KEYS" or .name == "KMS_KEY_NAME"
      or .name == "GOOGLE_SDK_PYTHON_LOGGING_SCOPE" or .name == "GRPC_TRACE") | "\(.name) \(.value)"'
# expect exactly two lines:
#   CLAUDE_OWN_KEYS enabled
#   KMS_KEY_NAME projects/<project>/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys
# and no line for either logging variable
curl -s -o /dev/null -w '%{http_code}\n' https://shelfwright.app/health              # 200
curl -s -o /dev/null -w '%{http_code}\n' https://shelfwright.app/api/me/claude-key   # 401 (signed out)
```

- The run's step "Live smoke test (/health + auth enforcement)" is green, and the serving revision is the run's.
- **Settings:** sign in at shelfwright.app, open Settings: the "Your own Claude key" section is there, below Libraries,
  with the paste field and "Check and save". (Before the switch it is absent.)
- If the key ring, the key or the grant is missing, the deploy still succeeds (nothing checks KMS at start-up); the
  first save then answers "Shelfwright cannot store a key right now." Go back to section 2.

## 4. O6: your own key first (this also finishes #190: the first real Claude turn in production)

### 4.1 The key and the first message

1. In the Anthropic Console, create a **workspace of its own** for this test, set its **spend limit**, and create an API
   key in it. Keep the Console tab open; the key is shown once.
2. Before pasting, note the workspace's usage and cost for today in the Console (proof b, below, compares against it).
3. In Settings, paste the key and press "Check and save". The page should say **"Your key is saved and working."**, show
   "Key ending ...XXXX" (the last four characters), "Saved <today>", "Working", and the switch **On**. The paste field
   is empty afterwards.
4. Send **one** chat message. The reply's label should name the Claude model and say "your key".

### 4.2 What to read afterwards (WSL, then host Git Bash): counts only, never chat text

The `chat_route` line of that turn (stdout JSON, in `jsonPayload`):

```bash
gcloud logging read "resource.type=\"cloud_run_revision\" AND resource.labels.revision_name=\"$SERVING\" AND jsonPayload.message=\"chat_route\"" \
  --project "$PROJECT" --freshness=1h --limit=20 \
  --format 'value(timestamp,jsonPayload.provider,jsonPayload.why,jsonPayload.outcome,jsonPayload.kind,jsonPayload.offered)'
```

**The proof that your key answered** is a line with `provider anthropic`, `why own_key`, `outcome answered`. A stop at
routing reads `none own_key:<reason> stopped ...`; a failure on your key reads `anthropic own_key stopped <kind> ...`.

Usage rows (read-only, through the Cloud SQL proxy on 5433 as in `claude-web-chat-switch-on.md` section 3; the URL
piped inline, never written or printed). Counts and token sums only:

```bash
DATABASE_URL="$(wsl -d Ubuntu bash -lc 'gcloud secrets versions access latest --secret=librarian-db-url' \
  | sed -E 's#@/#@127.0.0.1:5433/#; s#\?host=[^&]*##')" .venv/Scripts/python - <<'PY'
import os
from sqlalchemy import create_engine, text
with create_engine(os.environ["DATABASE_URL"]).connect() as conn:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    for row in conn.execute(text(
        "select vendor, model, count(*), count(distinct turn_id), sum(input_tokens), sum(output_tokens)"
        " from usage where key_source = 'reader' and created_at > now() - interval '1 hour'"
        " group by vendor, model order by vendor, model"
    )):
        print(tuple(row))
    print("user_credentials rows:", conn.execute(text("select count(*) from user_credentials")).scalar_one())
PY
```

Expect rows with `vendor anthropic` (one per model the reply used) and one row `vendor shelfwright`, model
`own_key_turn_hold`, zero tokens: the turn's place under your daily cap (ADR-151). **Any count of model calls must leave
`vendor = 'shelfwright'` out**: it is a placeholder, not a call. `user_credentials rows: 1` (yours) while nobody else
has been told.

**Dollars:** the Console's usage for the test workspace, against the tokens above. The Console is the truth for cost;
Shelfwright keeps no price list for a reader's key.

### 4.3 Proof (b): the key check is free

Pressing "Check and save" made one request, `GET /v1/models?limit=1`, and no message. Compare the workspace's cost in
the Console between the note you took in 4.1 step 2 and just after the save, before your first chat message (the
Console's usage can lag by some minutes: look again later for that time window). Expect no charge for the check.
"Try again" in Settings appears only for a key marked "Not working", so to repeat the check on a working key use
"Replace" and paste the same key again (one more check, no charge expected). Record what you see on #192.

### 4.4 Proof (a), that a stored key does not open for another reader: not run (decided, owner, 1 Jan 2027)

**Decided: not run; accepted.** A manual proof against production, which needs a short decrypt grant on the key to a
person, is not standard practice and costs more than it buys here. The binding is a documented property of Google's
KMS that every user of it relies on; only you can write to the database, so nobody else can copy a ciphertext onto
another reader's row; and Shelfwright has about 15 readers.

**What is evidenced at every seal:** the key store keeps a key only if KMS's encrypt response confirms that it received
the additional authenticated data (the binding to reader and vendor) matching the checksum Shelfwright sent:
`response.verified_additional_authenticated_data_crc32c is True`, with the plaintext and ciphertext checksums, in
`src/agentic_librarian/core/claude_keys.py` (the request at lines 302 to 312, the check at lines 317 to 324). A save
whose response fails it is refused ("Shelfwright cannot store a key right now."). So every stored key was sealed with
its binding.

**What stays untested:** only that Google's real service refuses to open a ciphertext with a mismatched binding (tests
show a fake KMS refusing it). The procedure that would test it is kept in the appendix at the end of this runbook, not
part of the switch-on, for a later decision of yours only. Impersonating the runtime account or new code in the service
would also test it: both not recommended (wider access, or code on the key's path that opens keys for other ids).

### 4.5 Balanced: a few messages, and the measured cost

Balanced is the default preset. Send three to five ordinary messages (a request for recommendations, a follow-up, one
that makes the Librarian search the web). Then, for that time window: the Console's cost for the workspace, divided by
the number of messages; and the token sums from 4.2. Record the measured cost per message on #192. The Settings page's
cost lines are estimates and are to be replaced by measured ones afterwards: they are the `cost` strings of the
`PRESETS` array in `frontend/src/components/ClaudeKeySettings.tsx` (lines 34 to 43 on main; Balanced's is line 40,
Economy's line 35, Best's line 42).

## 5. Your manual checks, at your own screen

No assistant may do these (they need your own browser, phone and screen reader):

1. **Password managers:** paste a key in Settings in **Chrome** and in **Firefox**. Does either offer to save it as a
   password? (The field is a plain text field masked with CSS, outside any form, with `autoComplete="off"` and the
   attributes common password managers read as "ignore this field". Only a browser that cannot mask text with CSS, such
   as an older Firefox, gets the fallback: a password field with `autoComplete="new-password"`, which may offer to save.
   `frontend/src/components/ClaudeKeySettings.tsx`, the paste field; `frontend/src/lib/maskText.ts`.) If one offers,
   note the browser and its version on #192; do not save it.
2. **A real phone:** the Settings tab with the key section, and in the chat the three stacked buttons of a stop on your
   key ("Open Settings", "Try again", "Answer with the standard model"). To see them, set your daily limit to 1 in
   Settings and send two messages: the second stops with "Claude did not answer this message: your Claude key has
   reached your daily limit." Pressing "Answer with the standard model" answers it, labelled "Standard model: your daily
   limit was reached". Set the limit back afterwards.
3. **"Open Settings"** (it opens in a new tab) lands on the key section, with its heading "Your own Claude key" focused.
4. **A screen reader** on the held "Open Settings" link: what it announces, and that the new tab is said.

## 6. A standing operator rule

**Never set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or `GRPC_TRACE` on the service** (nor run the `google` loggers at DEBUG).
Google's KMS client would log every request and response, and gRPC's tracing writes a channel's bytes before TLS: a
reader's plaintext key included. The key store refuses every KMS call while either is set, so breaking the rule stops
every own-key turn ("Shelfwright could not use your key just now") rather than leaking keys. The deploy never sets
either (a test pins their absence from `deploy.yml` and `Dockerfile.api`); neither may be added by hand.

## Reminders

- Rotate the Anthropic key used for local eval runs now that your own key lives in Settings (decided 1 Jan 2027); after
  rotating, put the new key into your local `.env` yourself.
- Decide whether to rotate the Hardcover, Google Books and Google search keys as well.

## 7. O7: tell readers

Only after sections 3 to 6 came out as expected. Your announcement; a draft you could use:

> You can now use your own Claude API key for Shelfwright's chat: paste it in Settings, under "Your own Claude key".
> Your key then pays for every Claude call of each reply, its web searches included, and what goes to Anthropic with
> each message is the message itself, your reading history and ratings, your To Read list and past suggestions.
> Shelfwright's standard model stays free, and you can switch your key off or remove it at any time.

## 8. Switching off

**The ordinary way (WSL), after telling readers:**

```bash
gh variable delete CLAUDE_OWN_KEYS --repo "$REPO"
gh workflow run deploy.yml --ref main --repo "$REPO"
```

The new revision has neither `CLAUDE_OWN_KEYS` nor `KMS_KEY_NAME`: `--set-env-vars` replaces the whole set (gcloud's
reference for `run deploy`: "All existing environment variables will be removed first"), and the deploy adds them only
while the Variable says `enabled`. Settings hides the section, routing reads no key row, and every reader is back on
today's behaviour. Stored keys stay in the table, sealed; only a reader's Remove deletes one.

**Switching off answers readers who have a key on with the standard model, without a press** (accepted, owner, 1 Jan
2027). It is the one place where that happens. It concerns you switching the whole feature off for everyone with the
Variable, never one reader's own choice: a reader who switches their own key off or removes it in Settings has chosen
the standard model themselves. With the Variable off (and the allow-list empty), a reader's message is a plain standard turn: the
reply carries no label at all, like every standard reply today, and their earlier replies on their key lose their
"your key" label on reload too (the label is read back only while the allow-list or this switch is on). Nothing on the
screen says their key is no longer used. This is your deliberate act, and the feature is then off as before it existed,
so **for a planned switch-off, tell readers first, then switch off.** The emergency stop of section 9, by contrast,
keeps stop-and-ask: a reader's message stops and no other model answers without their press.

**Check the serving revision** with the read-back of section 3: no `CLAUDE_OWN_KEYS` or `KMS_KEY_NAME` line, and
`/api/me/claude-key` signed in answers `{"available": false}` (Settings shows no key section). If the switch-off
deploy's live smoke failed, the job rolled traffic back to the revision before it, **which still has the feature on**:
use the emergency stop below, then fix forward, or route traffic by hand to a revision without it (`rollback.md`
section 2).

**Coming back:** set the Variable and deploy again (section 3). The stored keys open again, because the key name is the
same. **Never point the service at another key name** (another ring, key or project): every stored row would be refused.

## 9. Emergency stop: every stored key unreadable at once (WSL)

Disable the key's version (or versions). From that moment KMS opens nothing it sealed:

```bash
gcloud kms keys versions list --key "$KEY" --keyring "$RING" --location "$REGION" --project "$PROJECT" \
  --format 'value(name.basename(),state)'
gcloud kms keys versions disable 1 --key "$KEY" --keyring "$RING" --location "$REGION" --project "$PROJECT"
# repeat for every ENABLED version the list shows
```

**What readers then see:** a reader whose key is on sends a message, and it **stops and asks**: "Claude could not be
started for this message: Shelfwright could not use your key just now." with "Try again" and "Answer with the standard
model". No other model answers unless they press the second button, for that message. Saving a key in Settings answers
"Shelfwright cannot store a key right now." Readers without a key are not affected. Nothing is marked "Not working" (a
key the store could not open is never blamed on the key, ADR-151). Follow with the ordinary switch-off above (telling readers first), so
readers stop meeting the stop.

**Coming back:** `gcloud kms keys versions enable 1 --key "$KEY" --keyring "$RING" --location "$REGION" --project
"$PROJECT"` (each version you disabled). Every stored key opens again at the next message.

**Never destroy a version that still seals rows.** Destroying is scheduled (the key's scheduled-destruction period,
shown by `gcloud kms keys describe`; a version can be restored until then) and then permanent: every key it sealed is
lost, and each reader must paste theirs again.

**At once, for your own key only:** revoke it in the Anthropic Console. Your next message stops with "Anthropic did not
accept your Claude key" and "Open Settings"; the key is then marked "Not working".

## 10. What is not proven even after this runbook

- **The binding against Google's real KMS:** that it refuses a ciphertext with a mismatched binding was deliberately
  not proven in production (section 4.4, decided 1 Jan 2027); every seal confirms the binding was received. The
  procedure, for a later decision only: the appendix.
- **IAM cannot keep the enrichment handlers from the key:** they run in the same service as the same account (plan
  section 6.2). Inside the service the line is code (an import guard and the key passed only as an argument).
- **Anthropic, for key kinds other than yours:** whether listing models (the check) works for organization-scoped,
  service-account and workspace keys; whether a key scoped to a whole organization is refused when sending; the HTTP
  status of "no credit"; whether a refused request is free; a new account's rate and ramp limits on a reader's first
  turns (plan section 10).
- **Key prefixes:** the Admin prefix the check refuses comes from the SDK's reference text, not a page read here.
- **KMS latency and price per decrypt** on every own-key turn: not measured. Watch the turn times in the first days.
- **Anthropic's terms** for an app taking its users' keys: accepted by you on 16 Dec; withdrawn if Anthropic objects.
- **No account deletion exists,** and `user_credentials.user_id` has no `ON DELETE`: deleting by hand an account that
  has a key row fails on the foreign key.
- **Memory:** Python cannot wipe a string; a reader's plaintext key stays in the instance's memory until collected
  (ADR-149, ADR-151). Only a memory dump could show it.
- **The cap's edges** (ADR-151): a process killed between the placeholder and its give-back counts one turn that may
  have made no call; clock skew between the two instances at UTC midnight can let one extra turn through.
- **gRPC's tracing read once:** a `GRPC_TRACE` present at start-up and removed before a key call keeps tracing on,
  unseen by the store's check; only the operator rule of section 6 prevents it.
- **Password managers, the phone layout and screen readers:** only your checks of section 5 show them.
- **The proof in 4.3 rests on the Console's usage page,** which can lag and groups by time window; a charge too small to
  show is not excluded.

## Appendix (optional, not part of the switch-on): testing the binding against real KMS

**Not part of switching on, and not run.** You decided on 1 Jan 2027 not to run it (section 4.4). It stays here only in
case you decide otherwise later, on an explicit decision of your own. It was written without a rehearsal against real
KMS. It needs a short grant on the key to your own account (`roles/cloudkms.cryptoKeyDecrypter`, on the key alone): while
it stands your account can decrypt every stored key, so run it only while yours is the only row, and remove the grant
at once afterwards (step 3 below), whatever step 2 printed.

Host Git Bash, Cloud SQL proxy up, before O7.

**Attempt 1 is a real decrypt of your own key, by your own account, into `/dev/null`.** It is the control: it shows
that this very command, with these very bytes, opens the key when the binding names you. Attempt 2 is the test: the
same bytes through the same command, bound to a made-up reader id, must be refused. Only the pair proves anything: a
refusal alone could come from the command itself (how gcloud reads the binding file, a flag, the bytes on the way), and
your chat turn in 4.1 opened the key on a different path (the service's Python client).

**What the script shows and keeps:** one Python script reads your row in a read-only transaction and runs
`gcloud kms decrypt` in WSL twice, with the ciphertext on standard input. Your reader id goes to WSL only in an
environment variable (`WSLENV`), never on a command line, in the terminal or in a file. It prints only: the sha256 of
the bytes it sent; for each attempt its label, the sha256 WSL received, gcloud's exit status, and whether gcloud's error
text contained `INVALID_ARGUMENT` or `PERMISSION_DENIED`. gcloud's own output is never printed (its plaintext goes to
`/dev/null`, its error text is only searched for those two words). **Written without a rehearsal against real KMS:** what
gcloud prints on a failed decrypt was not observed here, which is why only those two words are looked for.

```bash
# 1. Yours is the only stored key (the usage script of 4.2 prints "user_credentials rows: 1"), then the grant.
wsl -d Ubuntu bash -lc "gcloud kms keys add-iam-policy-binding $KEY --keyring $RING --location $REGION --project $PROJECT \
  --member=user:\$(gcloud config get-value account 2>/dev/null) --role=roles/cloudkms.cryptoKeyDecrypter"

# 2. The control and the test. IAM changes can take a minute or two to apply: PERMISSION_DENIED means wait, run again.
read -r -p "Your sign-in email: " EMAIL
DATABASE_URL="$(wsl -d Ubuntu bash -lc 'gcloud secrets versions access latest --secret=librarian-db-url' \
  | sed -E 's#@/#@127.0.0.1:5433/#; s#\?host=[^&]*##')" EMAIL="$EMAIL" .venv/Scripts/python - <<'PY'
import base64, hashlib, os, re, subprocess, sys
from sqlalchemy import create_engine, text

PROJECT = os.environ["PROJECT"]
EXPECTED_KEY = f"projects/{PROJECT}/locations/us-central1/keyRings/librarian/cryptoKeys/reader-keys"
MADE_UP = "00000000-0000-4000-8000-000000000000"
# In WSL: the base64 ciphertext from stdin; the sha256 of the bytes received; one decrypt, its plaintext to /dev/null,
# the binding read from a process substitution of $AAD (from WSLENV); gcloud's stdout discarded, its stderr kept for
# the Python side to search, never shown.
WSL_COMMAND = (
    'ct=$(cat); printf "sha=%s\\n" "$(printf %s "$ct" | base64 -d | sha256sum | cut -c1-64)"; '
    'printf %s "$ct" | base64 -d | gcloud kms decrypt --key reader-keys --keyring librarian --location us-central1 '
    f'--project {PROJECT} --ciphertext-file=- --plaintext-file=/dev/null '
    '--additional-authenticated-data-file=<(printf %s "$AAD") >/dev/null; echo "exit=${PIPESTATUS[2]}"'
)

with create_engine(os.environ["DATABASE_URL"]).connect() as conn:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    rows = conn.execute(text(
        "select c.encrypted_key, c.kms_key_name, c.user_id from user_credentials c join users u on u.id = c.user_id"
        " where u.email = lower(:e) and c.vendor = 'anthropic'"), {"e": os.environ["EMAIL"]}).all()
if len(rows) != 1:
    sys.exit(f"expected your one key row, found {len(rows)}")
ciphertext, key_name, own_id = bytes(rows[0][0]), rows[0][1], str(rows[0][2])
if key_name != EXPECTED_KEY:
    sys.exit("your row was sealed with another key name; stop and read why")
sent = hashlib.sha256(ciphertext).hexdigest()
print("sent sha256", sent)


def attempt(label: str, reader_id: str) -> int | None:
    env = dict(os.environ, AAD=f"shelfwright/user_credentials/v1/{reader_id}/anthropic", WSLENV="AAD/u")
    done = subprocess.run(["wsl", "-d", "Ubuntu", "bash", "-c", WSL_COMMAND], input=base64.b64encode(ciphertext),
                          env=env, capture_output=True, timeout=120)
    out = done.stdout.decode(errors="replace")
    received = re.search(r"^sha=([0-9a-f]{64})$", out, re.M)
    status = re.search(r"^exit=(\d+)$", out, re.M)
    err = done.stderr.decode(errors="replace")
    print(f"{label}: received sha256 {received.group(1) if received else '?'}"
          f" | same bytes: {bool(received) and received.group(1) == sent}"
          f" | exit status: {status.group(1) if status else '?'}"
          f" | INVALID_ARGUMENT: {'INVALID_ARGUMENT' in err} | PERMISSION_DENIED: {'PERMISSION_DENIED' in err}")
    return int(status.group(1)) if status else None


if attempt("attempt 1 (control, your own id)", own_id) != 0:
    sys.exit("the control did not open: this run proves nothing; attempt 2 was not made")
attempt("attempt 2 (test, a made-up id)", MADE_UP)
PY
unset EMAIL

# 3. Remove the grant at once, whatever step 2 said, and read the key's policy back (one binding, the runtime account).
wsl -d Ubuntu bash -lc "gcloud kms keys remove-iam-policy-binding $KEY --keyring $RING --location $REGION --project $PROJECT \
  --member=user:\$(gcloud config get-value account 2>/dev/null) --role=roles/cloudkms.cryptoKeyDecrypter"
wsl -d Ubuntu bash -lc "gcloud kms keys get-iam-policy $KEY --keyring $RING --location $REGION --project $PROJECT --format json"
```

`PROJECT` must be exported in Git Bash (the script builds the key name from it and stops if your row's differs). The
WSL side uses plain `bash -c`, not a login shell, so that nothing in a profile can print into the output; `gcloud` must
be on WSL's default `PATH` for that (if it is not, the exit status reads `127`: stop, as for any output not listed).

**Reading step 2:**

- **The proof:** every line says `same bytes: True`; attempt 1 has `exit status: 0`; attempt 2 has an exit status that
  is not 0 and `INVALID_ARGUMENT: True`. Same bytes, same command: only the reader id in the binding differed.
- Attempt 1 fails with `PERMISSION_DENIED: True`: the grant has not applied yet. Wait a minute and run step 2 again.
- Attempt 1 fails any other way (`INVALID_ARGUMENT`, no word, `?`, `127`): the script stops and **the run proves
  nothing**: the command or the path is at fault, not the binding. Record what it printed on #192.
- `same bytes: False` on any line: the bytes were damaged on the way; the run proves nothing.
- **Attempt 2 has `exit status: 0`: the binding does not hold.** Nothing was shown (the plaintext went to `/dev/null`),
  but stop: remove the grant (step 3), switch off (section 8), tell nobody, and record it on #192.
- **Any other output** (an error from the script, `?` where a value should be, attempt 2 refused with
  `PERMISSION_DENIED`): stop, remove the grant (step 3) and read the policy back, and record on #192 what it printed.

Record on #192 what step 2 printed: every line may be quoted (the sha256 values are hashes
of ciphertext and reveal nothing; no id or key is printed).
