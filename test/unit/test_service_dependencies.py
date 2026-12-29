"""What the web service needs from the lock, and what it must not pull back in (GH #190, a first part of #383).

Dagster was retired (ADR-134). It had also been the only reason the `standard` extra of uvicorn was installed;
these probes keep both facts from changing silently with a later lock.
"""

import importlib
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# The service's entry module, the queue's endpoints (Cloud Tasks targets) and the passes they run, plus the
# one-off CSV pipeline that replaced Dagster's assets.
SERVICE_MODULES = [
    "agentic_librarian.api.main",
    "agentic_librarian.api.internal",
    "agentic_librarian.api.imports",
    "agentic_librarian.enrichment.two_phase",
    "agentic_librarian.orchestration.assets",
]

# A fresh interpreter where `dagster` cannot be imported, whatever this venv holds: the probe does not depend on
# the local environment still having it installed.
_PROBE = """
import importlib, sys

class _NoDagster:
    def find_spec(self, name, path=None, target=None):
        if name == "dagster" or name.startswith(("dagster.", "dagster_")):
            raise ImportError(f"{name} is retired (ADR-134)")
        return None

sys.meta_path.insert(0, _NoDagster())
for module in sys.argv[1:]:
    importlib.import_module(module)
loaded = sorted(m for m in sys.modules if m == "dagster" or m.startswith(("dagster.", "dagster_")))
assert not loaded, loaded
"""


def _locked_packages() -> set[str]:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    return {package["name"] for package in lock["package"]}


def test_the_service_and_the_queue_endpoints_import_without_dagster():
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, *SERVICE_MODULES],
        cwd=REPO_ROOT,
        # This checkout's source first, whichever checkout the venv was installed from.
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]


def test_the_lock_holds_no_dagster():
    assert not {name for name in _locked_packages() if name.startswith("dagster")}


def test_the_lock_keeps_the_servers_event_loop_and_http_parser():
    """Production starts uvicorn with no --loop/--http, so it runs on uvloop and httptools whenever they are
    installed; losing them would quietly move the server to asyncio's loop and h11."""
    assert {"uvloop", "httptools"} <= _locked_packages()


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(
            "uvloop", marks=pytest.mark.skipif(sys.platform == "win32", reason="uvloop does not install on Windows")
        ),
        "httptools",
    ],
)
def test_uvicorn_finds_its_fast_loop_and_parser(module):
    # The same reason as above, checked in the environment the suite runs in.
    importlib.import_module(module)
