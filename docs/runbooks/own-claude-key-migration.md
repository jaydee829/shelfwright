# Runbook — the own-key store migration (`f9a0b1c2d3e4`, GH #192 slice 1, ADR-149)

**Audience:** the owner, who runs every step on his word. Nothing here is run by an assistant. Modelled on
`messages-answered-by-migration.md` (how `e8f9a0b1c2d3` was applied).

**What it does:** adds seven nullable columns to `user_credentials` (`key_hint`, `enabled`, `preset`, `daily_cap`,
`status`, `status_reason`, `status_at`), one check constraint on `daily_cap` (empty, or 1 to 200), and one nullable
`turn_id` column to `usage`. No default, no index, no backfill. On Postgres 16 each ADD COLUMN changes the catalog only;
the check scans `user_credentials`, which is empty. While it waits for its locks (at most 5 s, `lock_timeout`), model
calls that write `usage` queue behind it; a lock timeout rolls everything back together, and the upgrade can simply be
run again.

**Operator rule, from now on: never set `GOOGLE_SDK_PYTHON_LOGGING_SCOPE` or `GRPC_TRACE` on the service** (nor run it
with the `google` loggers at DEBUG). Google's KMS client would log every request and response it sends, and gRPC's
tracing (`secure_endpoint`, `tcp`, `event_engine_endpoint_data`) writes a channel's bytes to stderr before TLS: a reader's
plaintext key included. The key store refuses every KMS call while either variable is present or those loggers are
enabled for DEBUG (ADR-149), so breaking the rule stops own-key turns rather than leaking keys. Not covered: gRPC reads
`GRPC_TRACE` once, at the process's first channel, so a value set at start-up and removed from the environment before a
key call keeps tracing on unseen; the rule is what prevents that.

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
transaction) and prints counts and names, never a row. It exits non-zero, naming the check, on anything but the expected
state. It writes the counts and the names of both tables' indexes and constraints (never the database URL, never a row)
to `own-key-precheck.json` in the checkout (git ignores it), for step 4 to compare against.

It needs no git: the migration file's blob id is computed in Python from the file's bytes, so it runs in a worktree
mounted into a container too. A checkout whose files have CRLF line endings will be refused; use a checkout with LF.
Each script also runs as `python -c "$(cat script)"` from the checkout's root, with `DATABASE_URL` and `PYTHONPATH=src`
set.

```bash
uv run python - <<'EOF'
import hashlib, json, os, sys

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

FILE = "alembic/versions/f9a0b1c2d3e4_own_claude_key_store.py"
REVIEWED_BLOB = "e5e4badfa80c5cb9ec9d8e13a6ec4ec140b24345"  # the reviewed file's git blob id
CREDENTIAL_COLUMNS = ("key_hint", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at")
TABLES = ("usage", "user_credentials")


def refuse(why: str) -> None:
    sys.exit(f"REFUSED: {why}")


def blob_id(path: str) -> str:
    """The id git gives a file's bytes as a blob (what `git hash-object` prints), computed without a repository."""
    with open(path, "rb") as source:
        data = source.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def names(connection, table: str) -> dict:
    indexes = connection.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = :t"), {"t": table}
    ).scalars().all()
    constraints = connection.execute(
        text("SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"), {"t": f"public.{table}"}
    ).scalars().all()
    return {"indexes": sorted(indexes), "constraints": sorted(constraints)}


blob = blob_id(FILE)
if blob != REVIEWED_BLOB:
    refuse(f"the migration file is not the reviewed one ({blob}); a CRLF checkout is refused too: use LF")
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
            " WHERE table_schema = 'public' AND ("
            " (table_name = 'user_credentials' AND column_name = ANY(:names))"
            " OR (table_name = 'usage' AND column_name = 'turn_id'))"
        ),
        {"names": list(CREDENTIAL_COLUMNS)},
    ).scalars().all()
    if present:
        refuse(f"columns already present: {sorted(present)}")
    snapshot = {table: names(connection, table) for table in TABLES}
    if "ck_user_credentials_daily_cap" in snapshot["user_credentials"]["constraints"]:
        refuse("the daily-cap check already exists")
    counts = {table: connection.execute(text(f"SELECT count(*) FROM public.{table}")).scalar_one() for table in TABLES}
    if counts["user_credentials"]:
        refuse(f"user_credentials holds {counts['user_credentials']} rows; nothing on main writes it, so read why first")
engine.dispose()
with open("own-key-precheck.json", "w", encoding="utf-8") as out:
    json.dump({"counts": counts, "names": snapshot}, out, indent=2, sort_keys=True)
print(f"OK: prod at e8f9a0b1c2d3, single head f9a0b1c2d3e4, reviewed file, columns and check absent, counts={counts}")
print(f"names={json.dumps(snapshot, sort_keys=True)}")
EOF
```

## 3. Migrate

```bash
uv run alembic upgrade head      # expect: e8f9a0b1c2d3 -> f9a0b1c2d3e4
```

A lock timeout ("canceling statement due to lock timeout") changes nothing: run it again.

## 4. Read back: one script that refuses on any other state, then stop the proxy

The same shape as step 2: `DATABASE_URL` for this command only, a read-only transaction, counts and names printed,
never a row or the URL. It reads step 2's `own-key-precheck.json` and exits non-zero, naming the check, unless:
production is at `f9a0b1c2d3e4`; the eight new columns exist in `public` with `is_nullable = 'YES'` and no default; the
check exists; `user_credentials` still has 0 rows and as many as before; `usage` has at least as many rows as before (chat
keeps writing it between the two steps, so equality is checked only for `user_credentials`); and each table's indexes and
constraints are step 2's plus exactly `ck_user_credentials_daily_cap` on `user_credentials`, and that constraint's
definition is the 1-to-200 check. The definition is compared as `pg_get_constraintdef` prints it, lower-cased, with
every space and parenthesis removed (Postgres adds parentheses of its own), against
`checkdaily_capisnullordaily_cap>=1anddaily_cap<=200`.

```bash
uv run python - <<'EOF'
import json, os, sys

from sqlalchemy import create_engine, text

EXPECTED = {
    ("user_credentials", name)
    for name in ("key_hint", "enabled", "preset", "daily_cap", "status", "status_reason", "status_at")
} | {("usage", "turn_id")}
TABLES = ("usage", "user_credentials")
NEW_CHECK = "ck_user_credentials_daily_cap"
# pg_get_constraintdef's text, lower-cased, spaces and parentheses removed.
NEW_CHECK_DEFINITION = "checkdaily_capisnullordaily_cap>=1anddaily_cap<=200"


def refuse(why: str) -> None:
    sys.exit(f"REFUSED: {why}")


def names(connection, table: str) -> dict:
    indexes = connection.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename = :t"), {"t": table}
    ).scalars().all()
    constraints = connection.execute(
        text("SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"), {"t": f"public.{table}"}
    ).scalars().all()
    return {"indexes": sorted(indexes), "constraints": sorted(constraints)}


with open("own-key-precheck.json", encoding="utf-8") as saved:
    before = json.load(saved)
engine = create_engine(os.environ["DATABASE_URL"])
with engine.connect() as connection:
    connection.execute(text("SET TRANSACTION READ ONLY"))
    version = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if version != ["f9a0b1c2d3e4"]:
        refuse(f"production is at {version}, not f9a0b1c2d3e4")
    rows = connection.execute(
        text(
            "SELECT table_name, column_name, is_nullable, column_default FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name IN ('usage', 'user_credentials')"
        )
    ).all()
    found = {(table, column): (nullable, default) for table, column, nullable, default in rows}
    missing = sorted(EXPECTED - set(found))
    if missing:
        refuse(f"columns missing: {missing}")
    wrong = sorted(key for key in EXPECTED if found[key] != ("YES", None))
    if wrong:
        refuse(f"columns not nullable or with a default: {wrong}")
    after = {table: names(connection, table) for table in TABLES}
    definitions = connection.execute(
        text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conname = :name AND conrelid = to_regclass('public.user_credentials')"
        ),
        {"name": NEW_CHECK},
    ).scalars().all()
    counts = {table: connection.execute(text(f"SELECT count(*) FROM public.{table}")).scalar_one() for table in TABLES}
engine.dispose()
normalised = ["".join(c for c in definition.lower() if c not in " ()") for definition in definitions]
if normalised != [NEW_CHECK_DEFINITION]:
    refuse(f"{NEW_CHECK} is defined as {definitions}, not the 1-to-200 check")
if counts["user_credentials"] != 0 or counts["user_credentials"] != before["counts"]["user_credentials"]:
    refuse(f"user_credentials has {counts['user_credentials']} rows, before {before['counts']['user_credentials']}")
if counts["usage"] < before["counts"]["usage"]:
    refuse(f"usage has {counts['usage']} rows, fewer than before ({before['counts']['usage']})")
for table in TABLES:
    if after[table]["indexes"] != before["names"][table]["indexes"]:
        refuse(f"{table} indexes changed: {before['names'][table]['indexes']} -> {after[table]['indexes']}")
    added = {NEW_CHECK} if table == "user_credentials" else set()
    expected = sorted(set(before["names"][table]["constraints"]) | added)
    if after[table]["constraints"] != expected:
        refuse(f"{table} constraints are {after[table]['constraints']}, expected {expected}")
print(f"OK: prod at f9a0b1c2d3e4, eight columns nullable with no default, the check present, counts={counts}")
EOF
```

Stop the proxy. `own-key-precheck.json` holds counts and index and constraint names only; delete it when done.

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
