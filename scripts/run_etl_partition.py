"""One-off ETL run for a single CSV in data/raw.

Usage (inside the app container):
    AGENT_BACKEND=claude MLFLOW_TRACKING_URI=file:///tmp/mlruns_etl \
        python scripts/run_etl_partition.py <partition_key>

Runs raw_history -> enriched_metadata -> vectorized_tropes for data/raw/<key>.csv,
writing the enriched works to the Postgres DB; any failure is raised (non-zero exit). AGENT_BACKEND=claude
enriches off the Claude Max subscription (the scouts read it at construction); default/'adk' uses Gemini.
MLFLOW_TRACKING_URI is set to a local file store so the enrichment step's mlflow logging doesn't hit the compose
server's DNS-rebinding guard (see docs/project_notes/bugs.md).
"""

from __future__ import annotations

import os
import sys

# Robustness for multi-hour runs: when ETL_LOCAL_SRC is set, the code+data live in a container-local
# copy. Prepend that src and drop /app (the OneDrive-backed bind mount) from sys.path so no mid-run
# import scans the flaky mount (it has intermittently raised OSError [Errno 5] on /app/scripts).
_local_src = os.environ.get("ETL_LOCAL_SRC")
if _local_src:
    sys.path.insert(0, _local_src)
    sys.path = [p for p in sys.path if not p.startswith("/app")]

# The imports below must come after the sys.path rewrite above, hence the E402 waivers.
import logging  # noqa: E402

from agentic_librarian.db.session import DatabaseManager  # noqa: E402
from agentic_librarian.orchestration.assets import run_partition  # noqa: E402
from agentic_librarian.orchestration.scout_tiers import create_scout_manager  # noqa: E402


def main(partition_key: str) -> int:
    run_partition(partition_key, db_manager=DatabaseManager(), scout_manager=create_scout_manager())
    print(f"partition={partition_key} success=True")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if len(sys.argv) != 2:
        print("usage: python scripts/run_etl_partition.py <partition_key>", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
