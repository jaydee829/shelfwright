# Runbook — the messages "who answered" migration (`e8f9a0b1c2d3`, GH #190 slice 7, S4, ADR-146)

**Audience:** the owner, who runs every step on his word. Nothing here is run by an assistant. Modelled on how
`d7e8f9a0b1c2` was applied on 30 Dec 2026 (the record on #190).

**What it does:** adds four nullable `VARCHAR` columns to `messages` (`provider`, `model`, `key_source`,
`fallback_reason`): no default, no index, no backfill. On Postgres 16 that changes the catalog only. While it waits for
its lock (at most 5 s, `lock_timeout`), chat statements on `messages` queue behind it; a lock timeout rolls all four
ADD COLUMNs back together, and the upgrade can simply be run again.

**Order:** back up → pre-checks → migrate → read back → health of the PREVIOUS image → merge #448, #455, then #457 →
read back the deploy. #448 and #455 may merge before or after the migration (a database ahead of an image only warns);
#457 only after it (the start-up guard refuses its image on a database without it).

All database steps go through the Cloud SQL proxy, with the database URL piped inline from Secret Manager as the
project's prod recipe does (never written to disk or printed). The checkout is PR #457's head.

## 1. Back up, and record the id

```bash
gcloud sql backups create --instance=librarian-sql --description="pre messages answered_by migration (#190)"
gcloud sql backups list --instance=librarian-sql --limit=1   # note the id; status must be SUCCESSFUL
```

## 2. Pre-checks: one script that refuses on any other state

Run from the PR's checkout, with `DATABASE_URL` in the environment for this command only. It reads only (a read-only
transaction) and prints a count, never a row. It exits non-zero, naming the check, on anything but the expected state.

```bash
uv run python - <<'EOF'
import os, subprocess, sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

FILE = "alembic/versions/e8f9a0b1c2d3_messages_answered_by.py"
REVIEWED_BLOB = "3fa899a4aedc3c6c4dd8db79cc1531504ab78f97"  # git hash-object of the reviewed file
COLUMNS = ("provider", "model", "key_source", "fallback_reason")


def refuse(why: str) -> None:
    sys.exit(f"REFUSED: {why}")


blob = subprocess.run(["git", "hash-object", FILE], capture_output=True, text=True, check=True).stdout.strip()
if blob != REVIEWED_BLOB:
    refuse(f"the migration file is not the reviewed one ({blob})")
heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
if heads != ["e8f9a0b1c2d3"]:
    refuse(f"the checkout's heads are {heads}, not the single head e8f9a0b1c2d3")
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as connection:
    connection.execute(text("SET TRANSACTION READ ONLY"))
    version = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if version != ["d7e8f9a0b1c2"]:
        refuse(f"production is at {version}, not d7e8f9a0b1c2")
    present = connection.execute(
        text(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'messages' AND column_name = ANY(:names)"
        ),
        {"names": list(COLUMNS)},
    ).scalars().all()
    if present:
        refuse(f"columns already present: {sorted(present)}")
    count = connection.execute(text("SELECT count(*) FROM messages")).scalar_one()
engine.dispose()
print(f"OK: prod at d7e8f9a0b1c2, single head e8f9a0b1c2d3, reviewed file, columns absent, messages={count}")
EOF
```

## 3. Migrate

```bash
uv run alembic upgrade head      # expect: d7e8f9a0b1c2 -> e8f9a0b1c2d3
```

A lock timeout ("canceling statement due to lock timeout") changes nothing: run it again.

## 4. Read back (read-only), then stop the proxy

The same connection pattern as step 2, checking: `alembic_version` is `e8f9a0b1c2d3`; `messages` has the four columns,
each `is_nullable = 'YES'` with `column_default IS NULL` (`information_schema.columns`); the row count equals step 2's;
the constraints (`pg_constraint`) and indexes (`pg_indexes`) of `messages` are the same as before. Stop the proxy.

## 5. Health of the PREVIOUS image, before any merge

The serving revision (the image before #457) now runs on the new schema; it never names the columns.

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://shelfwright.app/health     # 200
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="librarian-api"
  AND (severity>=ERROR OR httpRequest.status>=500)' --freshness=15m --limit=20   # nothing new
```

## 6. Merge, deploy, read back

Merge #448, #455, then #457, each on its own green checks; after #457's deploy: health 200, the start-up guard passed
(no "behind" error in the revision's logs), no 5xx.

## Undo (only on the owner's word)

`uv run alembic downgrade d7e8f9a0b1c2` drops the four columns and what they hold; nothing else on a row changes. An
image of #457 must not serve on the downgraded schema (the guard refuses it).
