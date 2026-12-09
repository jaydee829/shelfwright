"""Every automated install path must install the committed uv.lock, never resolve fresh (ADR-066).

The mcp 2.0 incident (bugs.md 2026-12-09) happened because CI, the deploy gate and the prod image
each ran an unpinned `pip install`. These probes fail if any of them drifts back, or if the paths
stop agreeing with each other (uv version, extras). They read the config as text/YAML — whether
the lock is *in sync* with pyproject.toml is `uv lock --check`'s job in CI, not this file's.
"""

import re
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PYTHON_WORKFLOWS = ["lint.yml", "deploy.yml"]
CI_SYNC = "uv sync --locked --extra dev --extra claude"


def _run_scripts(workflow: str) -> str:
    """All `run:` scripts of a workflow, comments stripped, joined."""
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    scripts = [step["run"] for job in doc["jobs"].values() for step in job["steps"] if "run" in step]
    return _strip_comments("\n".join(scripts))


def _strip_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _dockerfile(name: str) -> str:
    return _strip_comments((REPO_ROOT / name).read_text(encoding="utf-8"))


def _workflow_uv_version(workflow: str) -> str:
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    versions = [
        step["with"]["version"]
        for job in doc["jobs"].values()
        for step in job["steps"]
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert len(versions) == 1, f"{workflow}: expected exactly one setup-uv step, found {len(versions)}"
    return versions[0]


def test_lockfile_is_committed_next_to_pyproject():
    assert (REPO_ROOT / "uv.lock").is_file()


@pytest.mark.parametrize("workflow", PYTHON_WORKFLOWS)
def test_workflow_installs_from_the_lock(workflow):
    scripts = _run_scripts(workflow)
    assert CI_SYNC in scripts
    assert "pip install" not in scripts, f"{workflow} resolves outside the lock"


@pytest.mark.parametrize("workflow", PYTHON_WORKFLOWS)
def test_workflow_fails_on_a_stale_lock(workflow):
    assert "uv lock --check" in _run_scripts(workflow)


@pytest.mark.parametrize("workflow", PYTHON_WORKFLOWS)
def test_workflow_pins_setup_uv_to_a_commit(workflow):
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    assert re.search(r"uses: astral-sh/setup-uv@[0-9a-f]{40}\b", text)


def test_deploy_triggers_on_lock_changes():
    # PyYAML parses the bare `on:` key as boolean True (YAML 1.1).
    doc = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text(encoding="utf-8"))
    paths = doc[True]["push"]["paths"]
    assert "uv.lock" in paths
    assert "pyproject.toml" in paths


def test_prod_image_installs_the_lock_without_extras():
    text = _dockerfile("Dockerfile.api")
    syncs = re.findall(r"uv sync[^\n]*", text)
    assert len(syncs) == 2  # dependency layer + project layer
    assert all("--locked" in s and "--no-editable" in s for s in syncs)
    assert "--extra" not in text and "--all-extras" not in text
    assert "pip install" not in text


def test_dev_image_installs_the_lock():
    text = _dockerfile("Dockerfile")
    assert "uv export --locked --extra dev --extra claude" in text
    assert "--require-hashes" in text
    # The only other install is the project itself, which must not pull unlocked deps.
    installs = re.findall(r"uv pip install[^\n]*", text)
    assert len(installs) == 2
    assert sum("--no-deps -e ." in i for i in installs) == 1


def test_image_builds_run_on_prs_that_change_their_inputs():
    # Neither image is built by the test job; without this workflow a broken dependency layer
    # would first fail on main (prod image) or on someone's next devcontainer rebuild.
    doc = yaml.safe_load((WORKFLOWS / "images.yml").read_text(encoding="utf-8"))
    paths = set(doc[True]["pull_request"]["paths"])
    assert {"pyproject.toml", "uv.lock", "Dockerfile", "Dockerfile.api", ".dockerignore"} <= paths
    scripts = _run_scripts("images.yml")
    assert "docker build -f Dockerfile.api " in scripts
    assert "docker build -f Dockerfile " in scripts
    assert "/health" in scripts


def test_pandas_floor_admits_only_versions_that_define_the_filtered_warning():
    # filterwarnings names pandas.errors.Pandas4Warning; pytest resolves that class at startup,
    # so any pandas the requirement admits must define it (pandas 2.x does not).
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "error::pandas.errors.Pandas4Warning" in config["tool"]["pytest"]["ini_options"]["filterwarnings"]
    (pandas_req,) = [r for r in map(Requirement, config["project"]["dependencies"]) if r.name == "pandas"]
    assert not pandas_req.specifier.contains("2.3.3")
    assert pandas_req.specifier.contains("3.0.0")


def test_one_uv_version_everywhere():
    prod = re.search(r"ghcr\.io/astral-sh/uv:(\S+)", _dockerfile("Dockerfile.api"))
    dev = re.search(r"astral\.sh/uv/([^/\s]+)/install\.sh", _dockerfile("Dockerfile"))
    assert prod and dev
    versions = {
        "lint.yml": _workflow_uv_version("lint.yml"),
        "deploy.yml": _workflow_uv_version("deploy.yml"),
        "Dockerfile.api": prod.group(1),
        "Dockerfile": dev.group(1),
    }
    assert len(set(versions.values())) == 1, versions
    assert re.fullmatch(r"\d+\.\d+\.\d+", versions["lint.yml"]), "pin an exact uv release, not a tag like latest"
