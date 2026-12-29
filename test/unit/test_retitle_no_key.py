"""The retitle needs a database and nothing else (runbook `retitle-works.md`): no Gemini key, no `.env`.

Run as the operator runs it, in a process of its own. Both key variables are set empty, so that no `.env` found up
the tree can fill them in (`load_dotenv` leaves a variable that is set). The database is one nobody listens on: the
tool must get as far as asking for it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_tool_runs_without_a_gemini_key(tmp_path):
    env = {
        **os.environ,
        "GEMINI_API_KEY": "",
        "GOOGLE_SEARCH_API_KEY": "",
        "DATABASE_URL": "postgresql://nobody:nothing@127.0.0.1:9/nowhere?connect_timeout=2",
        "PYTHONPATH": str(ROOT / "src"),
        "MLFLOW_DISABLE_AGENT_HINT": "1",
    }
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "retitle_works.py"), "--report", str(tmp_path / "r.json")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
    )
    said = done.stdout + done.stderr
    assert "Gemini" not in said and "GEMINI_API_KEY" not in said, said[-2000:]
    assert done.returncode == 1 and "REFUSED: the database rejected the run" in done.stdout, said[-2000:]
    assert not (tmp_path / "r.json").exists()
