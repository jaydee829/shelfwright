# Runbook — the own-key store migration (`f9a0b1c2d3e4`, GH #192 slice 1, ADR-149)

**Audience:** the owner, who runs every step on his word. Nothing here is run by an assistant. Modelled on
`messages-answered-by-migration.md` (how `e8f9a0b1c2d3` was applied).

**What it does:** adds seven nullable columns to `user_credentials` (`key_hint`, `enabled`, `preset`, `daily_cap`,
`status`, `status_reason`, `status_at`), one check constraint on `daily_cap` (empty, or 1 to 200), and one nullable
`turn_id` column to `usage`. No default, no index, no backfill. On Postgres 16 each ADD COLUMN changes the catalog only;
the check scans `user_credentials`, which is empty. While it waits for its locks (at most 5 s, `lock_timeout`), model
calls that write `usage` queue behind it; a lock timeout rolls everything back together, and the upgrade can simply be
run again.

**What it does not do:** no KMS key, no IAM, no deploy setting. Nothing reads or writes the new columns until later
slices; slice 1's image never touches them on a request path.

**Order:** back up → pre-checks → migrate → read back → health of the PREVIOUS image → merge slice 1 → read back the
deploy. Slice 1 merges only after the migration (the start-up guard refuses its image on a database without it).

All database steps go through the Cloud SQL proxy, with the database URL piped inline from Secret Manager as the
project's prod recipe does (never written to disk or printed). The checkout is slice 1's PR head.

## 1. Back up, and record the id

```bash
gcloud sql backups create --instance=librarian-sql --description="pre own-key store migration (#192)"
gcloud sql backups list --instance=librarian-sql --limit=1   # note the id; status must be SUCCESSFUL
```

## 2. Pre-checks: one script that refuses on any other state

Run from the PR's checkout, with `DATABASE_URL` in the environment for this command only. It reads only (a read-only
transaction) and prints counts, never a row. It exits non-zero, naming the check, on anything but the expected state.

```bash
uv run python - <<'EOF'
import os, subprocess, sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

FILE = "alembic/versions/f9a0b1c2d3e4_own_claude_key_store.py"
REVIEWED_BLOB = "e5e4badfa80c5cb9ec9d8e13a6ec4ec140b24345"  # git hash-object of the reviewed file
CREDENTIAL_COLUMNS = ("key_hint", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at")


def refuse(why: str) -> None:
    sys.exit(f"REFUSED: {why}")


blob = subprocess.run(["git", "hash-object", FILE], capture_output=True, text=True, check=True).stdout.strip()
if blob != REVIEWED_BLOB:
    refuse(f"the migration file is not the reviewed one ({blob})")
heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
if heads != ["f9a0b1c2d3e4"]:
    refuse(f"the checkout's heads are {heads}, not the single head f9a0b1c2d3e4")
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as connection:
    connection.execute(text("SET TRANSACTION READ ONLY"))
    version = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if version != ["e8f9a0b1c2d3"]:
        refuse(f"production is at {version}, not e8f9a0b1c2d3")
    present = connection.execute(
        text(
            "SELECT table_name || '.' || column_name FROM information_schema.columns"
            " WHERE (table_name = 'user_credentials' AND column_name = ANY(:names))"
            " OR (table_name = 'usage' AND column_name = 'turn_id')"
        ),
        {"names": list(CREDENTIAL_COLUMNS)},
    ).scalars().all()
    if present:
        refuse(f"columns already present: {sorted(present)}")
    check = connection.execute(
        text("SELECT count(*) FROM pg_constraint WHERE conname = 'ck_user_credentials_daily_cap'")
    ).scalar_one()
    if check:
        refuse("the daily-cap check already exists")
    credentials = connection.execute(text("SELECT count(*) FROM user_credentials")).scalar_one()
    if credentials:
        refuse(f"user_credentials holds {credentials} rows; nothing on main writes it, so read why first")
    usage_rows = connection.execute(text("SELECT count(*) FROM usage")).scalar_one()
engine.dispose()
print(
    "OK: prod at e8f9a0b1c2d3, single head f9a0b1c2d3e4, reviewed file, columns and check absent,"
    f" user_credentials=0, usage={usage_rows}"
)
EOF
```

## 3. Migrate

```bash
uv run alembic upgrade head      # expect: e8f9a0b1c2d3 -> f9a0b1c2d3e4
```

A lock timeout ("canceling statement due to lock timeout") changes nothing: run it again.

## 4. Read back (read-only), then stop the proxy

The same connection pattern as step 2, checking: `alembic_version` is `f9a0b1c2d3e4`; `user_credentials` has the seven
columns and `usage` has `turn_id`, each `is_nullable = 'YES'` with `column_default IS NULL`
(`information_schema.columns`); `ck_user_credentials_daily_cap` exists (`pg_constraint`); `user_credentials` still has 0
rows and `usage` the count step 2 printed (or more, from chat since); the indexes of both tables (`pg_indexes`) are the
same as before. Stop the proxy.

## 5. Health of the PREVIOUS image, before any merge

The serving revision (the image before slice 1) now runs on the new schema; it never names the columns.

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://shelfwright.app/health     # 200
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="librarian-api"
  AND (severity>=ERROR OR httpRequest.status>=500)' --freshness=15m --limit=20   # nothing new
```

Send one chat message as yourself and check that a usage row was written (a count, read-only).

## 6. Merge, deploy, read back

Merge slice 1 on its own green checks; after its deploy: health 200, the start-up guard passed (no "behind" error in
the revision's logs), no 5xx.

## Undo (only on the owner's word)

`uv run alembic downgrade e8f9a0b1c2d3` drops the check and the eight columns and what they hold (nothing, until later
slices write them); every key's ciphertext, every usage row's counts and every message stay. An image of slice 1 must
not serve on the downgraded schema (the guard refuses it).
