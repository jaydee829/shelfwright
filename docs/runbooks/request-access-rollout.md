# Runbook: request-access sign-up rollout (GH #165, ADR-065)

Operator-run. Strangers who sign in with Google get a "request access" form; you get an
email with **Approve** / **Decline** links; approving creates their account. `SIGNUP_MODE`
stays `invite` throughout.

The feature ships **off** and turns on in two independent steps, so nothing here can break
a deploy:

| State | Requests stored | Operator emailed | Links work | How you approve |
|---|---|---|---|---|
| Table missing (pre-migration) | no — form falls back to "ask the operator" | no | no (503 page) | `librarian user invite` (as today) |
| Migrated, secrets not enabled | **yes** | no | no (503 page) | `librarian access list` / `approve` |
| Migrated + secrets enabled | yes | yes | yes | link, or CLI |

**Where each section runs:** same contexts as `lift1-multi-user-rollout.md` — gcloud and
the Cloud SQL proxy in a plain WSL shell at `~/agentic_librarian`; alembic and the
`librarian` CLI docker-wrapped. §3 reuses that runbook's proxy setup verbatim.

## §0 Order of operations (read first)

**Migrate BEFORE merging.** The startup migration guard (ADR-058) refuses to start a
revision whose migration head is ahead of the database, so merging first makes the
auto-deploy fail (safely — traffic stays on the old revision — but it fails). The old
code tolerates the new table: it is additive and nothing existing reads it.

1. §3 migrate prod → 2. §4 merge (deploys with the feature dormant) → 3. §1–§2 set up the
   mail sender + secrets → 4. §5 enable + redeploy → 5. §6 test.

§1–§2 can also be done before the merge; only §5 has to come after §2.

> **Status 2026-12-10:** steps 1–2 are done (prod is migrated, the feature is deployed
> dormant). What remains is §1 → §2 → §5 → §6, after the PR that moved the sender to
> Resend has merged and deployed (it changes the plain env values §5 relies on).

> If another PR with a migration merges first, this branch's migration
> (`d4e5f6a7b8c9`, `down_revision = a1b2c3d4e5f6`) must be re-pointed at the new head
> before merging — two heads make the guard (and `alembic upgrade head`) fail loudly.
> **Known collision (2026-12-09):** the payments branch (`b2c3d4e5f6a7_payments_table`,
> on `feat/kofi-subscriptions` and in PR #157) also has `down_revision = a1b2c3d4e5f6`. Decide the
> merge order BEFORE either migration touches prod: whichever migrates prod first leaves
> the database at a revision the other branch's alembic cannot locate until the second
> branch is re-pointed onto the first.

## §1 Resend: account, domain, API key (browser + DNS, one-time)

Mail goes out through [Resend](https://resend.com)'s SMTP relay as
`Shelfwright <access@shelfwright.app>`. The operator notice still arrives in
**shelfwright.app@gmail.com**; the "you're in" email carries
`Reply-To: shelfwright.app@gmail.com`, because nothing receives mail at
`access@shelfwright.app`. (Gmail with an app password still works — see "Alternative:
Gmail app password" at the end.)

What the app uses, from <https://resend.com/docs/send-with-smtp> (read 2026-12-10): host
`smtp.resend.com`, port `465` (implicit TLS — the only mode the mailer speaks), username
`resend`, password = a Resend API key. deploy.yml sets the first three and the From
address; only the API key is yours to create.

### 1a. Account

Sign up at <https://resend.com> (use shelfwright.app@gmail.com so the account and the
operator inbox are the same identity). The free plan is enough — see "Limits" below.

### 1b. Add and verify the domain

1. Dashboard → **Domains** → **Add Domain** → enter `shelfwright.app` → pick a region →
   leave the Return-Path subdomain at its default (`send`).
   Add the domain itself, not a subdomain: Resend only lets you send from addresses at the
   domain you verified, and the sender is `access@shelfwright.app`. (Resend recommends a
   subdomain such as `mail.shelfwright.app` to keep sending reputation separate. At this
   volume that is not worth an uglier address; if you ever choose it, the sender becomes
   `access@<that subdomain>` and `ACCESS_REQUEST_MAIL_FROM` in deploy.yml must change to
   match.)
2. Resend shows the DNS records to create. **Copy names and values from the dashboard, not
   from here** — they are generated per domain and must match exactly. Per Resend's docs,
   expect:

   | Purpose | Type | Name (host) | Value looks like |
   |---|---|---|---|
   | DKIM | `TXT` | `resend._domainkey` | `p=MIG…` (a long public key) |
   | SPF / Return-Path | `MX` | `send` | `feedback-smtp.<region>.amazonses.com`, priority 10 |
   | SPF / Return-Path | `TXT` | `send` | `v=spf1 include:amazonses.com ~all` |

   Resend's docs say the SPF part is "`TXT` and `MX` or `CNAME` records", so the dashboard
   may show a `CNAME` in place of the pair above. Add whatever it shows.
3. Add them at the registrar/DNS host for shelfwright.app. **Add only — change and delete
   nothing that is already there:**
   - Every record above lives on a *subdomain* (`send.shelfwright.app`,
     `resend._domainkey.shelfwright.app`). None belongs on the bare domain. The existing
     records on `shelfwright.app` itself (the A/AAAA records that point the site at Cloud
     Run, any `google-site-verification` or other `TXT`) must stay exactly as they are.
     The `MX` on `send` does not affect mail for the bare domain.
   - A hostname may hold only ONE SPF record (`v=spf1 …`). If `send` somehow already has
     one, merge the `include:` into it instead of adding a second; never paste Resend's SPF
     value onto the bare domain's `TXT`.
   - Most DNS hosts want the name WITHOUT the domain (`send`, not `send.shelfwright.app`);
     entering the long form creates `send.shelfwright.app.shelfwright.app`.
   - If the DNS host offers proxying (Cloudflare's orange cloud), turn it off for any
     `CNAME` Resend asks for, or verification never completes.
4. Back in Resend, start verification. It usually completes within about 15 minutes and
   can take up to 72 hours; after that, use **Restart verification**. Nothing in the app
   depends on it until §5.
5. **DMARC** (Resend's step after verification; do it): if `_dmarc.shelfwright.app` has no
   `TXT` record yet, add one — `v=DMARC1; p=none;` is the monitoring-only starting point.
   If one exists, leave it alone; a second DMARC record invalidates both.
6. In the domain's settings, keep **click tracking and open tracking off** (Resend's
   default). Click tracking rewrites links to pass through Resend, and the links in the
   operator notice are the credential (§5 box). Do
   not enable receiving (inbound) for the domain either: nothing reads it, and inbound
   mail counts against the quota.

### 1c. API key

1. Dashboard → **API Keys** → **Create API Key**. Name: `shelfwright-prod-smtp`.
2. Permission: **Sending access** (not Full access). Domain: restrict to
   **shelfwright.app**. That key can send mail from that one domain and nothing else — it
   cannot read sent mail, change the domain, or create other keys.
3. The key is shown once; Resend cannot show it again. Copy it and go straight to §2.
   Do not paste it into a chat, a file, a commit, or a command line — §2 reads it from a
   hidden prompt.

Revoke it at any time: API Keys → the key's **More options** → **Remove API key** (mail
then fails, requests keep being stored — §7 covers you). To rotate, create a new key and
add it as a new secret version (§8).

### Limits

Resend's free plan allows 100 emails/day and 3,000/month, at 10 requests/second
(<https://resend.com/docs/knowledge-base/account-quotas-and-limits>). The app sends at
most 20 operator notices per rolling 24 h (§8) plus one "you're in" per approval, so the
daily quota is out of reach unless you approve 80 people in a day. Past the quota a send
fails like any other failure: the request is stored, mail pauses 5 minutes, and §7 works.
Resend also pauses sending for accounts above a 4% bounce rate or 0.08% spam rate; every
recipient here is either you or a Google-verified address that just asked for the mail.

## §2 Create the two secrets and grant the runtime service account

Plain WSL shell. Neither value is ever written to a file or echoed.

```bash
cd ~/agentic_librarian && source infra/00-config.sh   # sets PROJECT_ID, RUNTIME_SA

# 1. Signing secret for the Approve/Decline links (random; never needs to be read by a human).
openssl rand -base64 48 | tr -d '\n' \
  | gcloud secrets create librarian-access-signing-secret --replication-policy=automatic --data-file=-

# 2. The Resend API key from §1c (prompted, not echoed, not in shell history). Paste it at
#    the prompt and press Enter; nothing is displayed.
read -rsp 'Resend API key: ' SMTP_RELAY_KEY; echo
printf '%s' "$SMTP_RELAY_KEY" \
  | gcloud secrets create librarian-smtp-password --replication-policy=automatic --data-file=-
unset SMTP_RELAY_KEY

# 3. Let the Cloud Run runtime SA read exactly these two.
for s in librarian-access-signing-secret librarian-smtp-password; do
  gcloud secrets add-iam-policy-binding "$s" \
    --member="serviceAccount:${RUNTIME_SA}" --role="roles/secretmanager.secretAccessor"
done

# 4. Check (prints names + who can read; never the values).
gcloud secrets list --filter='name~librarian-(access-signing-secret|smtp-password)' --format='value(name)'
gcloud secrets get-iam-policy librarian-smtp-password --format='value(bindings.members)'
```

The code treats a signing secret shorter than 32 characters as "not configured".

If `gcloud secrets create` answers that a secret already exists (an earlier attempt), keep
it and add the value as a new version instead: same pipe, ending in
`gcloud secrets versions add <name> --data-file=-`.

## §3 Migrate prod (BEFORE merge)

Follow `lift1-multi-user-rollout.md` §3 steps 1–2 to start the proxy and export
`PROD_DB_URL`, with this branch checked out in `~/agentic_librarian`
(`git fetch && git checkout feat/request-access-165`). Then:

```bash
# On-demand backup first (nightly backups + PITR also exist; this one is free insurance).
gcloud sql backups create --instance=librarian-sql --description="pre access_requests (#165)"

# Upgrade — NO stamp step (prod is already stamped; this only adds one table).
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest alembic upgrade head

# Verify.
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest \
  python -c 'from sqlalchemy import create_engine, text, inspect; from agentic_librarian.db.session import resolve_database_url; e = create_engine(resolve_database_url()); print("table:", "access_requests" in inspect(e).get_table_names()); c = e.connect(); print("alembic:", c.execute(text("SELECT version_num FROM alembic_version")).scalar()); print("users:", c.execute(text("SELECT count(*) FROM users")).scalar()); c.close()'
# pass: table: True; alembic: d4e5f6a7b8c9; users: unchanged count
```

The live (old) revision keeps serving: its guard sees an unknown-newer revision and
continues (ADR-058 "DB ahead").

Rollback of the migration, if ever needed: `alembic downgrade a1b2c3d4e5f6` drops only
`access_requests` (pending requests are lost; accounts already approved are in `users`
and unaffected).

## §4 Merge → auto-deploy (feature dormant)

Merge the PR. The deploy sets six plain env vars (`APP_BASE_URL`, `SMTP_HOST`,
`SMTP_PORT`, `SMTP_USERNAME`, `ACCESS_REQUEST_MAIL_FROM`, `ACCESS_REQUEST_NOTIFY_TO`) but
**no new secrets**, so it cannot fail on them. Result:
the form works and stores requests; no email is sent; decision links answer "Links are
switched off". Check with a second Google account that the form appears, or:

```bash
docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest librarian access list
```

## §5 Enable email + links

Only after §2 (a referenced secret that does not exist fails the deploy — the old revision
keeps serving, but nothing new ships until it is fixed), and only once the domain shows
**Verified** in Resend (§1b): before that Resend refuses the sender, every notice fails,
and requests wait for §7.

```bash
gh variable set ACCESS_REQUEST_SECRETS --body enabled --repo jaydee829/shelfwright
gh workflow run deploy.yml --ref main --repo jaydee829/shelfwright
gh run watch --repo jaydee829/shelfwright   # pick the run; wait for green

# Confirm the running revision has all eight settings (names only are printed).
gcloud run services describe librarian-api --region us-central1 \
  --format='value(spec.template.spec.containers[0].env[].name)' | tr ';' '\n' \
  | grep -E 'APP_BASE_URL|SMTP_(HOST|PORT|USERNAME|PASSWORD)|ACCESS_REQUEST_(MAIL_FROM|NOTIFY_TO|SIGNING_SECRET)'
```

**Do not** wire the secrets with `gcloud run services update --update-secrets` instead:
the workflow deploys with `--set-secrets`, which removes every secret not in its list, so
the next merge would silently switch the feature off again. The repo Variable is the
switch.

To turn it off again: `gh variable set ACCESS_REQUEST_SECRETS --body disabled` and re-run
the deploy.

> **The link is the credential — there is no sign-in on the decision page.** Whoever opens
> an Approve or Decline link can confirm it: no Google sign-in, no password, nothing else
> is checked. That is what makes it work from a phone, and it means a forwarded notice, a
> shared inbox, or a mailbox someone else can read is a way to approve that request (only
> that one request, only for 7 days, and it cannot be redirected to a different person).
> Notices go only to shelfwright.app@gmail.com. Do not forward them; if one does leak,
> rotate the signing secret (§8).

## §6 Test with a second Google account

Use an account that has never been invited (a personal alt is fine).

1. Private window → <https://shelfwright.app> → **Sign in with Google** as the alt.
   Expect "You're not on the list yet" with first/last name fields.
2. Submit real-looking names → "Request received". Reloading shows the same.
3. In the **shelfwright.app@gmail.com** inbox: one mail "Shelfwright access request:
   First Last" from `Shelfwright <access@shelfwright.app>`, with Approve and Decline
   links. It now arrives as ordinary incoming mail from another domain, so the old worry
   about Gmail filing self-sent mail without a phone alert no longer applies — but the
   first mail from a brand-new sending domain can land in Spam. If it did: **Not spam**,
   and add a Gmail filter (from:access@shelfwright.app → never send to Spam). Check the
   message's "Show original": SPF, DKIM and DMARC should all read PASS. That mailbox must
   be signed in with notifications on the phone you carry. (Do not auto-forward the notice
   to another mailbox: the links in it are the credential.)
4. Open **Approve** on your phone. You are NOT asked to sign in — the link itself is the
   credential (see the box above). You get a confirmation page that names the person and
   address. Nothing has changed yet — reload it to prove that.
5. Press **Approve access** → "Approved · Account created".
6. The alt's inbox gets "You're in" (check its Spam folder too — this is the one mail a
   stranger's provider has to accept). Press Reply there: the reply must be addressed to
   shelfwright.app@gmail.com, not to access@shelfwright.app, which receives nothing. Back
   in the alt's window: reload → straight into the
   app. (The "You're in · Continue" card appears only if the page re-checks its request
   before the sign-in probe does.)
7. Re-open the Approve link → "Already approved"; open the Decline link from the same
   mail → also "Already approved", nothing changes.

To test **Decline** use a third account (a decline is final for that address — they keep
seeing "Request received" and get no email). To reuse a test account afterwards:

```sql
DELETE FROM access_requests WHERE email = 'alt@example.com';
DELETE FROM users WHERE email = 'alt@example.com';   -- only if it has no history yet
```

## §7 Approving from the CLI (email down, link expired, or mail not enabled)

Same decision code as the link. Proxy + `PROD_DB_URL` as in §3.

```bash
run() { docker run --rm -v "$PWD":/app -w /app --add-host=host.docker.internal:host-gateway \
  -e DATABASE_URL="$PROD_DB_URL" agentic_librarian-app:latest "$@"; }
run librarian access list                       # pending requests + when you were last emailed
run librarian access approve friend@example.com
run librarian access decline spam@example.com
```

Run this way the container has no SMTP settings, so an approved person is **not**
emailed — the command says so; tell them yourself. A declined person can still be let in
later with `librarian user invite <email>`.

## §8 Operating notes

- **Links** expire after 7 days and are single-purpose: an Approve link cannot decline and
  vice versa; once a request is decided no link changes it. They are bearer links: anyone
  holding one can use it, with no sign-in.
- **Revoking someone**: delete their `users` row as usual. An old Approve link cannot
  recreate the account as long as their request is no longer `pending` — which is the case
  if you approved it by link/CLI, or invited them with `librarian user invite` on this
  version (the invite closes the request). Check with `librarian access list`: if they still
  appear there, run `librarian access decline <email>` as part of revoking.
- **Rotating the signing secret** (e.g. you forwarded a notice mail by mistake):
  `openssl rand -base64 48 | tr -d '\n' | gcloud secrets versions add librarian-access-signing-secret --data-file=-`
  then re-run the deploy. Every outstanding link dies; use §7 for anything still pending.
- **Rotating the Resend API key**: create a new key (§1c), then
  `read -rsp 'Resend API key: ' K; echo; printf '%s' "$K" | gcloud secrets versions add librarian-smtp-password --data-file=-; unset K`,
  re-run the deploy, and only then remove the old key in Resend. Removing the key in
  Resend is also the kill switch if it ever leaks.
- **Noise limits**: one request per address; a re-submit within 24 h updates the names
  without re-emailing you; at most 20 notices per rolling 24 h
  (`ACCESS_REQUEST_DAILY_EMAIL_CAP`). Requests beyond the cap are still stored — each
  notice ends with "Other requests still pending: N".
- **Missed notices**: if a notice could not be sent (mail down, cap reached, mail not yet
  enabled), it is sent the next time that person opens the app — not on a timer. After any
  failed send the app pauses mail for 5 minutes. `librarian access list` always shows
  everything pending, with "operator emailed: never" for the ones you were not told about.
- **Where tokens can be seen**: the link's token is in the URL, so it appears in Cloud Run
  request logs (readable by project IAM members only — who can already write the
  database). App logs record only a short fingerprint.

## Troubleshooting

- **No notice arrived** → Cloud Run logs, search `access-request`:
  `email failed: SMTPAuthenticationError (smtp_code=535)` = API key wrong or removed
  (redo §1c, add a new secret version, redeploy); `email failed:` with another SMTP error
  type or code (`SMTPSenderRefused`, `SMTPDataError`, `SMTPRecipientsRefused`, …) = Resend
  refused the message — check that the domain still shows Verified, that the key is
  restricted to shelfwright.app and not some other domain, and whether the Resend
  dashboard reports a quota or account pause;
  `mail settings are malformed`, `has no sender address` or `relay login but no SMTP_HOST`
  = a plain env value in deploy.yml is wrong (mail stays off rather than sending under a
  bad address); `daily notice cap reached`; `stored without a notice` = §5 not done, or
  mail is in its 5-minute pause after a failure. The request itself is stored: §7.
- **Notice arrives in Spam** → open "Show original" in Gmail. If SPF, DKIM or DMARC is
  not PASS, re-check the records in §1b against the Resend dashboard and add the DMARC
  record.
- **"Links are switched off"** on a link → the running revision has no (or a <32-char)
  `ACCESS_REQUEST_SIGNING_SECRET`: §5.
- **"This link isn't valid"** → the mail client truncated the URL, or the signing secret
  was rotated after the mail was sent. Use §7.
- **"Couldn't approve"** (CLI: `could not approve`) → the address already has an account
  linked to a *different* Google uid (they deleted and re-created their Google/Firebase
  account). See "Account recovery" in `lift1-multi-user-rollout.md`, then approve again.
- **Deploy fails after §5** with a secret-access error → the secret name or the IAM
  binding from §2 is missing. Fix it and re-run, or set the Variable back to `disabled`.
- **Form shows the old "Ask the operator for an invite" text** → the API answered 503:
  the migration (§3) has not been run against this database.

## Alternative: Gmail app password instead of Resend

Kept working on purpose (it was the original design); not what deploy.yml configures.
Mail then comes from shelfwright.app@gmail.com itself.

1. Sign in to Google as **shelfwright.app@gmail.com** →
   <https://myaccount.google.com/security> → turn on **2-Step Verification** →
   <https://myaccount.google.com/apppasswords> → app name `Shelfwright SMTP` → **Create**.
   Copy the 16-letter password and remove the spaces. It is shown once, can send mail as
   that account and nothing else, and is revoked on the same page.
2. Store it exactly as in §2 step 2 (it replaces the Resend key in
   `librarian-smtp-password`).
3. In deploy.yml's `--set-env-vars`: set `SMTP_USERNAME=shelfwright.app@gmail.com` and
   remove `SMTP_HOST`, `SMTP_PORT` and `ACCESS_REQUEST_MAIL_FROM` (the host defaults to
   `smtp.gmail.com:465` and the sender falls back to the login address when the login is
   an address). Update `test/unit/test_access_deploy_wiring.py` to match — it pins these
   values.
4. The notice is then sent from the mailbox to itself, and Gmail may file self-sent mail
   without a phone alert: add a filter (from:shelfwright.app@gmail.com
   subject:"Shelfwright access request" → never spam, mark important).
