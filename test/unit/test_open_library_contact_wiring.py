"""GH #201 (ADR-083): the Open Library contact lives in configuration, never in this public repo.

deploy.yml sets OPEN_LIBRARY_CONTACT on Cloud Run from a repo Variable, so it survives deploys
(--set-env-vars replaces the whole set) and an unset Variable deploys an empty value, which the
scout treats as unidentified (1 request a second). No file here may carry a real address for it:
tests use reserved placeholder domains (RFC 2606 / RFC 6761)."""

import re
from pathlib import Path

from agentic_librarian.scouts import open_library
from test.unit.test_access_deploy_wiring import _flag

REPO = Path(__file__).resolve().parents[2]
ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
RESERVED = re.compile(r"(^|\.)(example(\.(com|net|org))?|invalid|test|localhost)$", re.IGNORECASE)


def _env() -> dict[str, str]:
    return dict(pair.split("=", 1) for pair in _flag("set-env-vars").split(","))


def test_the_contact_comes_from_a_repo_variable_and_may_be_empty():
    assert _env()["OPEN_LIBRARY_CONTACT"] == "${{ vars.OPEN_LIBRARY_CONTACT || '' }}"


def test_an_empty_deployed_value_is_the_unidentified_pace():
    who = open_library.identity({"OPEN_LIBRARY_CONTACT": ""})

    assert (who.identified, who.min_interval) == (False, open_library.UNIDENTIFIED_INTERVAL_SECONDS)


def _files_that_mention_the_contact() -> list[Path]:
    roots = ("src", "scripts", "infra", "docs", ".github", "test")
    suffixes = {".py", ".yml", ".yaml", ".sh", ".md", ".json", ".toml", ".txt"}
    return [
        path
        for root in roots
        for path in (REPO / root).rglob("*")
        if path.is_file()
        and path.suffix in suffixes
        and "OPEN_LIBRARY_CONTACT" in path.read_text(encoding="utf-8", errors="ignore")
    ]


def _open_library_material() -> list[tuple[str, str]]:
    """(where, text) for everything written about Open Library: its code, tests, recordings,
    the ISBN cross-check tests, and its sections of ADR-083 and key_facts. Other files (the
    deploy, the access-request tests) carry unrelated addresses of their own."""
    paths = [
        *REPO.joinpath("src").rglob("open_library.py"),
        *REPO.joinpath("test").rglob("*open_library*.py"),
        *REPO.joinpath("test", "data", "open_library").glob("*.json"),
        REPO / "test" / "unit" / "test_isbn_cross_check.py",
        REPO / "test" / "conftest.py",
    ]
    material = [(str(path.relative_to(REPO)), path.read_text(encoding="utf-8")) for path in paths]
    notes = REPO / "docs" / "project_notes"
    decisions = (notes / "decisions.md").read_text(encoding="utf-8")
    adr = decisions[decisions.index("### ADR-083") :]
    material.append(("decisions.md ADR-083", adr.split("\n### ", 1)[0]))
    facts = (notes / "key_facts.md").read_text(encoding="utf-8")
    section = facts[facts.index("## Catalog sources and the ISBN cross-check") :]
    material.append(("key_facts.md catalog sources", section.split("\n## ", 1)[0]))
    return material


def test_no_open_library_material_holds_a_real_address():
    """The owner's contact is a repo Variable, never written here; tests use placeholders."""
    offenders = [
        f"{where}: an address on {match.group(1)}"
        for where, text in _open_library_material()
        for match in ADDRESS.finditer(text)
        if not RESERVED.search(match.group(1))
    ]
    assert offenders == []


def test_the_contact_is_never_assigned_a_literal():
    """Only the deploy's Variable expression and test placeholders ever give it a value."""
    assignment = re.compile(r"OPEN_LIBRARY_CONTACT[\"']?\s*[=:,]\s*[\"']?([^\s'\",})]+)")
    for path in _files_that_mention_the_contact():
        for value in assignment.findall(path.read_text(encoding="utf-8", errors="ignore")):
            if "@" in value and not value.startswith("${{"):
                assert RESERVED.search(value.rsplit("@", 1)[-1]), f"{path.relative_to(REPO)} assigns it a literal"
