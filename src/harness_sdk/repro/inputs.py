"""Tier-1 inputs: sealed folders of recorded runs (cassettes and per-episode records).

Tier 1 rebuilds tables from what a recorded run left behind, without calling a model.
Those files are not in git (publishing them is a separate decision), so a tier-1 target
names its inputs as folders under an *input root* (``hcp-repro run --cassettes DIR``),
and each folder must be *sealed*: :func:`seal` writes ``INDEX.json`` into it, listing
every file with its size and SHA-256::

    {"files": [{"path": "a.agent.jsonl", "sha256": "...", "size": 1234}, ...],
     "format": "hcp-repro-inputs/1"}

:func:`open_inputs` checks a sealed folder before a target reads it: every listed file
must exist with the listed size and SHA-256, and every file present must be listed. Any
difference raises :class:`InputError`, so a table is never built from files other than
the sealed ones. The SHA-256 of ``INDEX.json`` itself (:attr:`InputSet.digest`) names
the whole input set; tier-1 tables print it, so a table can be traced to its inputs.
:func:`stage` copies a chosen list of files into a new folder and seals it.
Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

INDEX_NAME = "INDEX.json"
INDEX_FORMAT = "hcp-repro-inputs/1"
_CHUNK = 1 << 20


class InputError(Exception):
    """A tier-1 input folder that is missing, not sealed, or not what its index says."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _walk(directory: Path) -> Iterator[tuple[str, Path]]:
    """``(relative POSIX path, path)`` of every file under ``directory`` but the index."""
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        if path.is_symlink():
            raise InputError(f"{relative}: links are not allowed in an input folder")
        if path.is_dir():
            continue
        if not path.is_file():
            raise InputError(f"{relative}: not a regular file")
        if relative != INDEX_NAME:
            yield relative, path


def seal(directory: Path) -> Path:
    """Write ``directory/INDEX.json`` listing every file in it; the index path.

    Refuses a folder that is already sealed: delete the index to seal it again.
    """
    if not directory.is_dir():
        raise InputError(f"{directory} is not a folder")
    index = directory / INDEX_NAME
    if index.exists():
        raise InputError(f"{index} already exists; delete it to seal the folder again")
    files = [
        {"path": relative, "sha256": _sha256(path), "size": path.stat().st_size}
        for relative, path in _walk(directory)
    ]
    text = json.dumps({"files": files, "format": INDEX_FORMAT}, indent=1, sort_keys=True)
    index.write_text(text + "\n", encoding="utf-8")
    return index


def stage(directory: Path, files: Mapping[str, Path]) -> Path:
    """Copy ``files`` (input-relative POSIX path to source file) into the new folder
    ``directory`` and seal it; the index path. An experiment's own staging step chooses
    which files of a recorded run form its tier-1 input (records and cassettes, say, but
    not the harness's working folders)."""
    if directory.exists():
        raise InputError(f"{directory} already exists; stage into a new folder")
    for relative, source in sorted(files.items()):
        _safe(relative)
        if source.is_symlink() or not source.is_file():
            raise InputError(f"{source}: not a regular file")
        target = directory.joinpath(*PurePosixPath(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    directory.mkdir(parents=True, exist_ok=True)
    return seal(directory)


def _safe(relative: object) -> str:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise InputError(f"index entry {relative!r} is not a relative POSIX path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or ".." in pure.parts or pure.as_posix() != relative:
        raise InputError(f"index entry {relative!r} is not a plain relative path")
    if relative == INDEX_NAME:
        raise InputError(f"the index lists itself ({INDEX_NAME})")
    return relative


@dataclass(frozen=True)
class InputSet:
    """A sealed input folder whose files were checked against its index."""

    name: str
    directory: Path
    sha256: dict[str, str]
    digest: str

    def path(self, relative: str) -> Path:
        """The path of a listed file; :class:`InputError` for a file not in the index."""
        if relative not in self.sha256:
            raise InputError(f"{self.name}: {relative} is not in {INDEX_NAME}")
        return self.directory / relative

    def json(self, relative: str) -> Any:
        try:
            return json.loads(self.path(relative).read_text(encoding="utf-8"))
        except ValueError as error:
            raise InputError(f"{self.name}: {relative} is not JSON: {error}") from error

    def files(self, suffix: str = "") -> list[str]:
        """The listed files (relative paths, sorted) that end with ``suffix``."""
        return sorted(p for p in self.sha256 if p.endswith(suffix))

    def describe(self) -> str:
        """One deterministic line naming the input set, for a table's notes."""
        return (
            f"Inputs: `{self.name}`, {len(self.sha256)} files sealed in {INDEX_NAME} "
            f"(sha256 {self.digest})."
        )


def open_inputs(root: Path, name: str) -> InputSet:
    """Check the sealed folder ``root/name`` against its index; the checked input set."""
    directory = root / name
    if not directory.is_dir():
        raise InputError(
            f"input folder {name!r} not found under the input root; tier 1 reads recorded "
            "runs that are not in git: pass --cassettes DIR with DIR/" + name
        )
    index = directory / INDEX_NAME
    if not index.is_file():
        raise InputError(f"{name}/ is not sealed (no {INDEX_NAME}); run 'hcp-repro seal' on it")
    raw = index.read_bytes()
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise InputError(f"{name}/{INDEX_NAME} is not JSON: {error}") from error
    if not isinstance(document, dict) or document.get("format") != INDEX_FORMAT:
        raise InputError(f"{name}/{INDEX_NAME} is not an {INDEX_FORMAT} index")
    listed: dict[str, tuple[int, str]] = {}
    for entry in document.get("files") or []:
        if not isinstance(entry, dict):
            raise InputError(f"{name}/{INDEX_NAME}: malformed entry {entry!r}")
        relative = _safe(entry.get("path"))
        size, digest = entry.get("size"), entry.get("sha256")
        if not isinstance(size, int) or not isinstance(digest, str) or relative in listed:
            raise InputError(f"{name}/{INDEX_NAME}: malformed or repeated entry {relative}")
        listed[relative] = (size, digest)
    present = dict(_walk(directory))
    missing = sorted(set(listed) - set(present))
    extra = sorted(set(present) - set(listed))
    if missing or extra:
        parts = []
        if missing:
            parts.append(f"{len(missing)} listed file(s) missing (first: {missing[0]})")
        if extra:
            parts.append(f"{len(extra)} file(s) not in the index (first: {extra[0]})")
        raise InputError(f"{name}/ does not match {INDEX_NAME}: " + "; ".join(parts))
    for relative, (size, digest) in sorted(listed.items()):
        path = present[relative]
        if path.stat().st_size != size or _sha256(path) != digest:
            raise InputError(f"{name}/{relative} does not match its SHA-256 in {INDEX_NAME}")
    return InputSet(
        name=name,
        directory=directory,
        sha256={relative: digest for relative, (_, digest) in listed.items()},
        digest=hashlib.sha256(raw).hexdigest(),
    )


__all__ = [
    "INDEX_FORMAT",
    "INDEX_NAME",
    "InputError",
    "InputSet",
    "open_inputs",
    "seal",
    "stage",
]
