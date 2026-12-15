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

RETIRED VERSIONS. Before a prompt's text changes, its file is copied, byte for byte, to
``prompt_files/history/<name>.v<version>.md``. ``load(name, version)`` reads a retired version
from there, and inside ``pinned({...})`` a plain ``load(name)`` does, so a golden test or a
trial can render the text that produced older scout records. The guard checks every retired
copy against the manifest's pin for its version, so an old text cannot drift either.

Files are read through ``importlib.resources``, which is how the installed wheel in the
production image finds them.

OTHER FOLDERS. ``PromptStore(package)`` serves another package's ``prompt_files/`` with the
same format, manifest and history rules (the chat agents' prompts, ADR-096); the CLI takes
``--package <package>``. The module-level functions remain the style scout's store. The
module lives here because the style scout's folder came first, not because the others
depend on the style scout.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

PACKAGE = "agentic_librarian.style_vocab"
FOLDER = "prompt_files"
HISTORY = "history"
SUFFIX = ".md"
MANIFEST = "manifest.json"
UPDATE_COMMAND = "python -m agentic_librarian.style_vocab.prompt_store --update-manifest"

_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_KEY_LINE = re.compile(r"^([a-z][a-z0-9_.]*):[ \t]*(.*?)[ \t]*$")
_FENCE = "---\n"
_RETIRED_NAME = re.compile(r"^([a-z][a-z0-9_]*)\.v([1-9][0-9]*)\.md$")

# Versions pinned by `pinned`; empty outside it. Thread pools do not inherit it.
_PINS: ContextVar[Mapping[str, int] | None] = ContextVar("style_prompt_pins", default=None)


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


def _names_in(folder: Traversable) -> tuple[str, ...]:
    return tuple(sorted(entry.name[: -len(SUFFIX)] for entry in folder.iterdir() if entry.name.endswith(SUFFIX)))


def _load_from(folder: Traversable, where: str, known: Sequence[str], name: str, version: int | None) -> PromptFile:
    if name not in known:
        raise PromptFileError(f"no prompt file {name}{SUFFIX} in {where}")
    current = parse(name, folder.joinpath(f"{name}{SUFFIX}").read_text(encoding="utf-8"))
    if version is None or version == current.version:
        return current
    retired = folder.joinpath(HISTORY, f"{name}.v{version}{SUFFIX}")
    if not retired.is_file():
        raise PromptFileError(
            f"{name} version {version} has no file: the current file is version {current.version} and "
            f"{FOLDER}/{HISTORY}/{name}.v{version}{SUFFIX} does not exist"
        )
    prompt = parse(name, retired.read_text(encoding="utf-8"))
    if prompt.version != version:
        raise PromptFileError(f"{HISTORY}/{name}.v{version}{SUFFIX} says it is version {prompt.version}")
    return prompt


def _history_in(folder: Traversable) -> list[PromptFile]:
    folder = folder.joinpath(HISTORY)
    if not folder.is_dir():
        return []
    retired = []
    for entry in folder.iterdir():
        if not entry.name.endswith(SUFFIX):
            continue
        match = _RETIRED_NAME.match(entry.name)
        if match is None:
            raise PromptFileError(f"{HISTORY}/{entry.name} is not named <prompt>.v<version>{SUFFIX}")
        prompt = parse(match.group(1), entry.read_text(encoding="utf-8"))
        if prompt.version != int(match.group(2)):
            raise PromptFileError(f"{HISTORY}/{entry.name} says it is version {prompt.version}")
        retired.append(prompt)
    return sorted(retired, key=lambda prompt: (prompt.name, prompt.version))


@cache
def names() -> tuple[str, ...]:
    """Every prompt file's name, sorted."""
    return _names_in(_folder())


def load(name: str, version: int | None = None) -> PromptFile:
    """One prompt file, parsed. Read once per process.

    Args:
        name: The prompt's file name without ``.md``.
        version: A specific version; a retired one is read from ``history/``. None means
            the version ``pinned`` set for this name, else the current file.

    Raises:
        PromptFileError: No such prompt, or no file for the version asked.
    """
    if version is None:
        version = (_PINS.get() or {}).get(name)
    return _load(name, version)


@cache
def _load(name: str, version: int | None) -> PromptFile:
    return _load_from(_folder(), f"{PACKAGE}.{FOLDER}", names(), name, version)


@contextmanager
def pinned(versions: Mapping[str, int]) -> Iterator[None]:
    """Within the block, ``load(name)`` returns the pinned version of each named prompt.

    For tests and trials that render the text an older scout record was produced with.
    Production never pins. Pins nest: an inner block adds to the outer one's.
    """
    token = _PINS.set({**(_PINS.get() or {}), **versions})
    try:
        yield
    finally:
        _PINS.reset(token)


def load_history() -> list[PromptFile]:
    """Every retired version in ``history/``, parsed, sorted by name and version.

    Raises:
        PromptFileError: A file there is not named ``<name>.v<version>.md`` or its front
            matter gives another version.
    """
    return _history_in(_folder())


def load_all() -> list[PromptFile]:
    """Every prompt file, parsed."""
    return [load(name) for name in names()]


def versions(prompt_names: Iterable[str]) -> dict[str, int]:
    """``{name: version}`` for the named prompts: what a scout record stores (the pinned
    versions inside ``pinned``)."""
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


def manifest_problems(
    files: Sequence[PromptFile],
    manifest: Mapping[str, Mapping[str, str]],
    update_command: str = UPDATE_COMMAND,
) -> list[str]:
    """What is wrong between the prompt files and the manifest; empty when nothing is.

    A file is fine when the manifest pins its current version with its current hash and
    no later version. Versions of a file that no longer exists are history and are kept.

    Args:
        files: The current prompt files.
        manifest: ``{name: {version: sha256}}``.
        update_command: The command each problem tells the reader to run (the folder's own).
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
                f"versions only go up. Set 'version: {latest + 1}' in its front matter, then run {update_command}."
            )
        elif expected is None:
            problems.append(f"{file} version {prompt.version} is not in the manifest yet: run {update_command}.")
        elif expected != prompt.sha256:
            problems.append(
                f"{file} changed but its version is still {prompt.version}. A prompt's text may only change "
                f"with a new version, because records name the version that produced them: set "
                f"'version: {latest + 1}' in its front matter, then run {update_command}."
            )
    return problems


def history_problems(
    retired: Sequence[PromptFile], current: Sequence[PromptFile], manifest: Mapping[str, Mapping[str, str]]
) -> list[str]:
    """What is wrong with the retired copies; empty when nothing is.

    A retired copy must be byte-identical to what shipped under its version (its hash is
    the manifest's pin for that version) and older than the current file.
    """
    current_versions = {prompt.name: prompt.version for prompt in current}
    problems = []
    for prompt in retired:
        file = f"{HISTORY}/{prompt.name}.v{prompt.version}{SUFFIX}"
        if manifest.get(prompt.name, {}).get(str(prompt.version)) != prompt.sha256:
            problems.append(
                f"{file} does not match the manifest's pin for version {prompt.version}: a retired copy is the "
                "file exactly as it shipped (copy it from git history, front matter included)"
            )
        if prompt.version >= current_versions.get(prompt.name, prompt.version + 1):
            problems.append(f"{file} is not below the current version {current_versions[prompt.name]}")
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


# --- another package's prompt folder ------------------------------------------------------------------


class PromptStore:
    """The same file format, version guard and history rules for a ``prompt_files/`` folder in
    another package (the chat agents' prompts, ADR-096).

    The module-level functions above stay the style scout's store. A ``PromptStore`` is not
    affected by ``pinned``: those pins name style prompts, and a name may exist in both folders.
    Each instance reads a file at most once.
    """

    def __init__(self, package: str) -> None:
        """Args:
        package: The importable package whose ``prompt_files/`` folder this store serves.
        """
        self.package = package
        self._names: tuple[str, ...] | None = None
        self._loaded: dict[tuple[str, int | None], PromptFile] = {}

    @property
    def update_command(self) -> str:
        """The command that pins this folder's new versions."""
        if self.package == PACKAGE:
            return UPDATE_COMMAND
        return f"python -m {__name__} --package {self.package} --update-manifest"

    def files(self) -> Traversable:
        """The folder, through ``importlib.resources`` (how the installed wheel finds it)."""
        return resources.files(self.package).joinpath(FOLDER)

    def names(self) -> tuple[str, ...]:
        """Every prompt file's name, sorted."""
        if self._names is None:
            self._names = _names_in(self.files())
        return self._names

    def load(self, name: str, version: int | None = None) -> PromptFile:
        """One prompt file, parsed; a retired ``version`` is read from ``history/``.

        Raises:
            PromptFileError: No such prompt, or no file for the version asked.
        """
        key = (name, version)
        if key not in self._loaded:
            self._loaded[key] = _load_from(self.files(), f"{self.package}.{FOLDER}", self.names(), name, version)
        return self._loaded[key]

    def load_all(self) -> list[PromptFile]:
        """Every current prompt file, parsed."""
        return [self.load(name) for name in self.names()]

    def load_history(self) -> list[PromptFile]:
        """Every retired version in ``history/``, sorted by name and version."""
        return _history_in(self.files())

    def versions(self, prompt_names: Iterable[str]) -> dict[str, int]:
        """``{name: version}`` for the named prompts."""
        return {name: self.load(name).version for name in prompt_names}

    def manifest_path(self) -> Path:
        """The manifest in the source tree, where the update command writes it.

        Found through the package's search path, not ``resources.files``: for a namespace
        package (``agentic_librarian.scouts`` has no ``__init__.py``) that is a
        ``MultiplexedPath``, which is not a filesystem path.
        """
        spec = importlib.util.find_spec(self.package)
        if spec is None or not spec.submodule_search_locations:
            raise PromptFileError(f"{self.package} is not an importable package")
        return Path(next(iter(spec.submodule_search_locations))) / FOLDER / MANIFEST

    def read_manifest(self) -> dict[str, dict[str, str]]:
        """``{name: {version: sha256}}`` as the package ships it."""
        return json.loads(self.files().joinpath(MANIFEST).read_text(encoding="utf-8"))

    def problems(self, manifest: Mapping[str, Mapping[str, str]] | None = None) -> list[str]:
        """Every manifest and history problem of this folder; empty when there is none."""
        manifest = self.read_manifest() if manifest is None else manifest
        files = self.load_all()
        return manifest_problems(files, manifest, self.update_command) + history_problems(
            self.load_history(), files, manifest
        )


def main(argv: list[str] | None = None) -> int:
    """Print each prompt's version and any manifest problem; ``--update-manifest`` pins new versions.

    Returns:
        0 when the manifest matches (after an update, if asked), 1 otherwise.
    """
    parser = argparse.ArgumentParser(description="Prompt files: versions and the manifest guard.")
    parser.add_argument("--update-manifest", action="store_true", help="Pin new (file, version) pairs.")
    parser.add_argument(
        "--package", default=PACKAGE, help=f"The package whose {FOLDER}/ to check (default: the style scout's)."
    )
    args = parser.parse_args(argv)
    store = PromptStore(args.package)
    files = load_all() if args.package == PACKAGE else store.load_all()
    path = manifest_path() if args.package == PACKAGE else store.manifest_path()
    if args.update_manifest:
        try:
            added = update_manifest(files, path)
        except PromptFileError as error:
            print(f"REFUSED: {error}")
            return 1
        print("Pinned: " + (", ".join(added) if added else "nothing new"))
    for prompt in files:
        print(f"  {prompt.name}: version {prompt.version}")
    manifest = read_manifest(path)
    history = load_history() if args.package == PACKAGE else store.load_history()
    problems = manifest_problems(files, manifest, store.update_command) + history_problems(history, files, manifest)
    for problem in problems:
        print(f"PROBLEM: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
