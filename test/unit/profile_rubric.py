"""A stand-in judge question that is given the reader's profile.

No shipped question asks for the profile since ``customized`` was retired (GH #193, ADR-126). The code that
hands a profile over is kept for the next question that needs one, and these tests keep it honest.
"""

from __future__ import annotations

from pathlib import Path

from agentic_librarian.evals.rubrics import DEFAULT_RUBRICS, Rubric, load_rubrics

NAME = "suits_reader"
OWNER_QUESTION = "About the steps where the reader asked for book recommendations. Do the books suit this reader?"
TOML = f"""name = "{NAME}"
version = 1
applies_to = ["recommend"]
needs = ["reader_profile", "picks"]
question = "Do the books in the JUDGE steps suit this reader?"
instructions = "Yes when they do. Ignore length, tone and confidence."
"""


def shipped_and_profile_rubrics(directory: Path) -> dict[str, Rubric]:
    """The shipped rubric files and the stand-in, copied into ``directory`` (without ``judge.toml``) and loaded."""
    directory.mkdir(parents=True, exist_ok=True)
    for path in DEFAULT_RUBRICS.glob("*.v*.toml"):
        (directory / path.name).write_bytes(path.read_bytes())
    (directory / f"{NAME}.v1.toml").write_text(TOML, encoding="utf-8")
    return load_rubrics(directory)
