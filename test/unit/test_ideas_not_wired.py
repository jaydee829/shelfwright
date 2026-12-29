"""The parts of slice 1 are built and nothing in the chat uses them yet (GH #347, ADR-122).

The next pull request wires them in behind `CHAT_IDEAS`, and replaces this file by the tests of that switch.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "agentic_librarian"
NEW = ("agentic_librarian.ideas", "agentic_librarian.agents.helpers", "agentic_librarian.agents.gemini_helper")


def test_the_running_app_loads_none_of_it() -> None:
    """The web app, the agent mesh, the tools, the eval's runner and the command line, in one process."""
    code = (
        "import sys\n"
        "import agentic_librarian.api.main, agentic_librarian.agents.services, agentic_librarian.agents.gemini_chat\n"
        "import agentic_librarian.agents.tool_registry, agentic_librarian.chat.stream, agentic_librarian.cli\n"
        "import agentic_librarian.evals.runner\n"
        "print(agentic_librarian.api.main.__file__)\n"
        f"print([m for m in sys.modules if m.startswith({NEW!r})])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO / "src"), "GEMINI_API_KEY": "k", "HARDCOVER_API_KEY": "k"},
    )
    where, loaded = result.stdout.strip().splitlines()[-2:]
    assert Path(where).is_relative_to(REPO / "src")  # this checkout, not an installed one
    assert loaded == "[]"


def test_no_other_module_names_it() -> None:
    """An import inside a function would not show above."""
    names = re.compile(r"agentic_librarian\.ideas|agents\.helpers|gemini_helper|analyst_ideas|CHAT_IDEAS")
    own = {SRC / "agents" / "helpers.py", SRC / "agents" / "gemini_helper.py", *(SRC / "ideas").rglob("*.py")}

    using = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path not in own and names.search(path.read_text("utf-8"))
    ]

    assert using == []
