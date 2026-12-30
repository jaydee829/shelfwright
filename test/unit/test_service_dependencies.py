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

# Every entry point: the web service, the queue's endpoints (Cloud Tasks targets) and the passes they run, the import
# worker, the `librarian` and `librarian-eval` command lines, the MCP server, and the one-off CSV pipeline that replaced
# Dagster's assets. Alembic's env.py is left out: it reads `context.config` when imported, which exists only inside an
# alembic run; what it imports (db.models, db.session) is imported by the web service already.
ENTRY_MODULES = [
    "agentic_librarian.api.main",
    "agentic_librarian.api.internal",
    "agentic_librarian.api.imports",
    "agentic_librarian.enrichment.two_phase",
    "agentic_librarian.imports.worker",
    "agentic_librarian.cli",
    "agentic_librarian.evals.cli",
    "agentic_librarian.mcp.server",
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


def _lock_text() -> str:
    return (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")


def _locked_packages() -> set[str]:
    return {package["name"] for package in tomllib.loads(_lock_text())["package"]}


def _base_dependencies(lock_text: str) -> list[dict]:
    """The project's own base dependencies in the lock: what `uv sync --no-dev` installs into the production image,
    as opposed to its extras (`optional-dependencies`)."""
    (root,) = [p for p in tomllib.loads(lock_text)["package"] if p.get("source") == {"editable": "."}]
    return root["dependencies"]


def _production_installs(lock_text: str, name: str, extra: str | None = None) -> bool:
    """Whether production installs `name` (with `extra`) on every platform: a base dependency without a marker."""
    return any(
        dep["name"] == name and "marker" not in dep and (extra is None or extra in dep.get("extra", []))
        for dep in _base_dependencies(lock_text)
    )


def test_the_service_and_the_queue_endpoints_import_without_dagster():
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, *ENTRY_MODULES],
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


def test_production_keeps_the_servers_event_loop_and_http_parser():
    """Production starts uvicorn with no --loop/--http, so it runs on uvloop and httptools whenever they are
    installed; losing them would quietly move the server to asyncio's loop and h11. Being somewhere in the lock is not
    enough: under an extra, the production image (no extras) would not have them."""
    assert _production_installs(_lock_text(), "uvicorn", extra="standard")
    assert {"uvloop", "httptools"} <= _locked_packages()


def test_production_has_the_zone_package_on_every_platform():
    """Renamed zones that browsers send (Asia/Calcutta) come only from the `tzdata` package on the slim image
    (key_facts "The zone database")."""
    assert _production_installs(_lock_text(), "tzdata")


_ROOT_UNDER_DEV = """
[[package]]
name = "agentic-librarian"
version = "0.1.0"
source = { editable = "." }
dependencies = [
    { name = "tzdata", marker = "sys_platform == 'win32'" },
    { name = "uvicorn" },
]

[package.optional-dependencies]
dev = [
    { name = "tzdata" },
    { name = "uvicorn", extra = ["standard"] },
]
"""


@pytest.mark.parametrize(("name", "extra"), [("uvicorn", "standard"), ("tzdata", None)])
def test_the_production_check_refuses_a_lock_that_has_them_only_under_an_extra_or_a_marker(name, extra):
    assert not _production_installs(_ROOT_UNDER_DEV, name, extra=extra)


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


def test_production_has_the_anthropic_client():
    """ADK's Claude model class needs the `anthropic` package (GH #190); as an extra it would be missing in production."""
    assert _production_installs(_lock_text(), "anthropic")


_NO_ANTHROPIC_PROBE = """
import importlib, sys

for module in sys.argv[1:]:
    importlib.import_module(module)
loaded = sorted(m for m in sys.modules if m.split(".")[0] == "anthropic" or m.endswith(".anthropic_llm"))
assert not loaded, loaded
"""


def test_no_entry_point_imports_the_anthropic_client_at_start_up():
    """The Claude route imports `google.adk.models.anthropic_llm` (and with it `anthropic`) only when a Claude model is
    built (issues.md, #190): nothing of it may load, or read its settings, when the service starts on Gemini."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _NO_ANTHROPIC_PROBE,
            *ENTRY_MODULES,
            "agentic_librarian.agents.runtime",
            "agentic_librarian.agents.services",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]


def test_adks_claude_model_class_imports():
    # Import only: no client is built, so no credential is looked for in the environment or on disk.
    from google.adk.models.anthropic_llm import AnthropicLlm
    from google.adk.models.base_llm import BaseLlm

    assert issubclass(AnthropicLlm, BaseLlm)


# The web service and the queue's endpoints, and the Claude helper's own modules, which load the SDK only when a call
# is made (GH #190): `anthropic` is a production dependency, but nothing may import it at start-up.
_NO_ANTHROPIC_PROBE = """
import importlib, sys

for module in sys.argv[1:]:
    importlib.import_module(module)
loaded = sorted(m for m in sys.modules if m == "anthropic" or m.startswith("anthropic."))
assert not loaded, loaded[:5]
"""


def test_the_service_does_not_import_the_anthropic_client_at_start_up():
    modules = [
        "agentic_librarian.api.main",
        "agentic_librarian.api.internal",
        "agentic_librarian.api.imports",
        "agentic_librarian.imports.worker",
        "agentic_librarian.agents.claude_helper",
        "agentic_librarian.agents.claude_explorer",
    ]
    result = subprocess.run(
        [sys.executable, "-c", _NO_ANTHROPIC_PROBE, *modules],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "src"), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]
