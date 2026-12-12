"""The style scout's prompts, kept as versioned files (GH #14, ADR-079).

Each prompt the scout sends is one file in ``prompt_files/``: front matter, then the
template, used byte for byte::

    ---
    version: 2
    subject.work: one book
    ---
    Below is an evidence note about {subject}, ...

* ``version`` is required: a positive integer. It is recorded on every scout record that
  used the prompt (``style_scout_records.prompt_versions``), so a later change can be
  measured and only the entities scouted with the older text re-scouted.
* Any other ``key: value`` line is a named text the code picks by entity (``value``), for
  the few words that differ between a book, an author, a narrator and a recording.
* The body is everything after the closing ``---`` line, exactly as written, including
  whether it ends with a newline. The repository's whitespace hooks skip this folder.
* ``{name}`` (lower case, digits, underscores) is a placeholder; ``render`` refuses a
  missing or an unused value and substitutes once, so a title or a research note that
  contains ``{title}`` is never expanded. Any other brace is literal text.

What a placeholder receives is computed in Python (joined author names, the optional
series line, the vocabulary's field listing), so the files hold all of the prompt's own
wording and none of its logic.

THE VERSION GUARD. ``prompt_files/manifest.json`` pins the sha256 of every (file, version)
ever shipped. ``test_style_prompt_files.py`` fails when a file's text no longer matches the
hash pinned for its version: change a prompt, bump its version, then run
``python -m agentic_librarian.style_vocab.prompt_store --update-manifest``, which only ever
ADDS a (file, version) pair and refuses to re-pin one.

Files are read through ``importlib.resources``, which is how the installed wheel in the
production image finds them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path

PACKAGE = "agentic_librarian.style_vocab"
FOLDER = "prompt_files"
SUFFIX = ".md"
MANIFEST = "manifest.json"
UPDATE_COMMAND = "python -m agentic_librarian.style_vocab.prompt_store --update-manifest"

_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_KEY_LINE = re.compile(r"^([a-z][a-z0-9_.]*):[ \t]*(.*?)[ \t]*$")
_FENCE = "---\n"


class PromptFileError(ValueError):
    """A prompt file is malformed, is rendered with the wrong values, or the manifest
    may not be updated as asked."""


def sha256_of(text: str) -> str:
    """The hash the manifest pins: over the whole file, front matter included."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PromptFile:
    """One prompt file, parsed.

    Attributes:
        name: The file name without ``.md``; the key recorded on scout records.
        version: The front matter's ``version``.
        body: The template, verbatim.
        values: The front matter's other ``key: value`` lines.
        sha256: Hash of the whole file text.
    """

    name: str
    version: int
    body: str
    values: Mapping[str, str] = field(default_factory=dict)
    sha256: str = ""

    def value(self, key: str) -> str:
        """A named text from the front matter."""
        try:
            return self.values[key]
        except KeyError:
            raise PromptFileError(f"{self.name}{SUFFIX} has no front-matter value {key!r}") from None

    def placeholders(self) -> frozenset[str]:
        """The placeholder names the body uses."""
        return frozenset(_PLACEHOLDER.findall(self.body))

    def render(self, **values: str) -> str:
        """The body with every placeholder replaced, in one pass.

        Raises:
            PromptFileError: A placeholder has no value, or a value has no placeholder.
        """
        wanted = self.placeholders()
        missing, unused = sorted(wanted - values.keys()), sorted(values.keys() - wanted)
        if missing or unused:
            raise PromptFileError(f"{self.name}{SUFFIX}: missing values {missing}, values with no placeholder {unused}")
        return _PLACEHOLDER.sub(lambda match: values[match.group(1)], self.body)


def parse(name: str, text: str) -> PromptFile:
    """Parse one prompt file's text.

    Raises:
        PromptFileError: No front matter, no valid ``version``, a repeated or malformed
            key line, or an empty body.
    """
    unfenced = PromptFileError(f"{name}{SUFFIX} must open with front matter between two '---' lines")
    if not text.startswith(_FENCE):
        raise unfenced
    rest = text[len(_FENCE) :]
    if rest.startswith(_FENCE):
        header, body = "", rest[len(_FENCE) :]
    else:
        end = rest.find(f"\n{_FENCE}")
        if end < 0:
            raise unfenced
        header, body = rest[:end], rest[end + 1 + len(_FENCE) :]
    values: dict[str, str] = {}
    for line in header.split("\n") if header else []:
        match = _KEY_LINE.match(line)
        if match is None:
            raise PromptFileError(f"{name}{SUFFIX}: front matter line {line!r} is not 'key: value'")
        key, value = match.groups()
        if key in values:
            raise PromptFileError(f"{name}{SUFFIX}: front matter sets {key!r} twice")
        values[key] = value
    raw_version = values.pop("version", None)
    if raw_version is None or not raw_version.isdigit() or int(raw_version) < 1:
        raise PromptFileError(f"{name}{SUFFIX}: front matter needs 'version: <positive integer>', got {raw_version!r}")
    if not body.strip():
        raise PromptFileError(f"{name}{SUFFIX}: the prompt body is empty")
    return PromptFile(name, int(raw_version), body, values, sha256_of(text))


def _folder():
    return resources.files(PACKAGE).joinpath(FOLDER)


@cache
def names() -> tuple[str, ...]:
    """Every prompt file's name, sorted."""
    return tuple(sorted(entry.name[: -len(SUFFIX)] for entry in _folder().iterdir() if entry.name.endswith(SUFFIX)))


@cache
def load(name: str) -> PromptFile:
    """One prompt file, parsed. Read once per process."""
    if name not in names():
        raise PromptFileError(f"no prompt file {name}{SUFFIX} in {PACKAGE}.{FOLDER}")
    return parse(name, _folder().joinpath(f"{name}{SUFFIX}").read_text(encoding="utf-8"))


def load_all() -> list[PromptFile]:
    """Every prompt file, parsed."""
    return [load(name) for name in names()]


def versions(prompt_names: Iterable[str]) -> dict[str, int]:
    """``{name: version}`` for the named prompts: what a scout record stores."""
    return {name: load(name).version for name in prompt_names}


def current_versions() -> dict[str, int]:
    """``{name: version}`` for every prompt file."""
    return versions(names())


# --- the version guard --------------------------------------------------------------------------------


def manifest_path() -> Path:
    """The manifest in the source tree (the update command writes it; nothing at run time reads it)."""
    return Path(__file__).resolve().parent / FOLDER / MANIFEST


def read_manifest(path: Path | None = None) -> dict[str, dict[str, str]]:
    """``{name: {version: sha256}}``, every version ever pinned. From the package unless a path is given."""
    source = path if path is not None else _folder().joinpath(MANIFEST)
    return json.loads(source.read_text(encoding="utf-8"))


def _latest(pinned: Mapping[str, str]) -> int:
    return max((int(version) for version in pinned), default=0)


def manifest_problems(files: Sequence[PromptFile], manifest: Mapping[str, Mapping[str, str]]) -> list[str]:
    """What is wrong between the prompt files and the manifest; empty when nothing is.

    A file is fine when the manifest pins its current version with its current hash and
    no later version. Versions of a file that no longer exists are history and are kept.
    """
    problems = []
    for prompt in files:
        file = f"{prompt.name}{SUFFIX}"
        pinned = manifest.get(prompt.name, {})
        latest = _latest(pinned)
        expected = pinned.get(str(prompt.version))
        if prompt.version < latest:
            problems.append(
                f"{file} is at version {prompt.version}, but the manifest already pins version {latest}: "
                f"versions only go up. Set 'version: {latest + 1}' in its front matter, then run {UPDATE_COMMAND}."
            )
        elif expected is None:
            problems.append(f"{file} version {prompt.version} is not in the manifest yet: run {UPDATE_COMMAND}.")
        elif expected != prompt.sha256:
            problems.append(
                f"{file} changed but its version is still {prompt.version}. A prompt's text may only change "
                f"with a new version, because scout records name the version that produced them: set "
                f"'version: {latest + 1}' in its front matter, then run {UPDATE_COMMAND}."
            )
    return problems


def update_manifest(files: Sequence[PromptFile], path: Path | None = None) -> list[str]:
    """Pin every file's current (version, hash) that the manifest does not have yet.

    Never re-pins: a (file, version) already pinned with another hash, or a version below
    one already pinned, is refused and nothing is written.

    Returns:
        ``["<name> v<version>", ...]`` for what was added.

    Raises:
        PromptFileError: A file changed without a version bump, or its version went down.
    """
    path = path or manifest_path()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    added = []
    for prompt in files:
        pinned = manifest.setdefault(prompt.name, {})
        expected = pinned.get(str(prompt.version))
        if prompt.version < _latest(pinned):
            raise PromptFileError(
                f"{prompt.name}{SUFFIX} is at version {prompt.version} but version {_latest(pinned)} is pinned: "
                "versions only go up"
            )
        if expected == prompt.sha256:
            continue
        if expected is not None:
            raise PromptFileError(
                f"{prompt.name}{SUFFIX} changed but its version is still {prompt.version}: bump the version; "
                "the manifest is not re-pinned"
            )
        pinned[str(prompt.version)] = prompt.sha256
        added.append(f"{prompt.name} v{prompt.version}")
    ordered = {
        name: dict(sorted(pins.items(), key=lambda item: int(item[0]))) for name, pins in sorted(manifest.items())
    }
    path.write_text(json.dumps(ordered, indent=2) + "\n", encoding="utf-8", newline="\n")
    return added


def main(argv: list[str] | None = None) -> int:
    """Print each prompt's version and any manifest problem; ``--update-manifest`` pins new versions.

    Returns:
        0 when the manifest matches (after an update, if asked), 1 otherwise.
    """
    parser = argparse.ArgumentParser(description="Style scout prompt files: versions and the manifest guard.")
    parser.add_argument("--update-manifest", action="store_true", help="Pin new (file, version) pairs.")
    args = parser.parse_args(argv)
    files = load_all()
    if args.update_manifest:
        try:
            added = update_manifest(files)
        except PromptFileError as error:
            print(f"REFUSED: {error}")
            return 1
        print("Pinned: " + (", ".join(added) if added else "nothing new"))
    for prompt in files:
        print(f"  {prompt.name}: version {prompt.version}")
    problems = manifest_problems(files, read_manifest(manifest_path()))
    for problem in problems:
        print(f"PROBLEM: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
