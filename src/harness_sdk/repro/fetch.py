"""Pinned dataset fetchers: download, check the sha256, unpack.

The pins live in a manifest, ``repro/datasets.json`` in the repository::

    {"format": "hcp-repro-datasets/1",
     "datasets": [{"name": ..., "version": ..., "url": ..., "sha256": ..., "size": ...,
                   "filename": ..., "licence": ..., "source": ..., "use": ...}]}

:func:`fetch` downloads one dataset into ``<cache>/<name>/<filename>``, hashing as it
writes to a ``.part`` file, and keeps the file only when its size and sha256 match the
pin. A file already in the cache is hashed and reused when it matches; when it does not,
the fetch is refused and the file is left alone for the operator to inspect or delete.
The archive is then unpacked into ``<cache>/<name>/src``; a marker file holding the
archive's sha256 makes a second unpack a no-op. Standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import shutil
import tarfile
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Any

from harness_sdk.adapters.installer import sha256_file

MANIFEST_FORMAT = "hcp-repro-datasets/1"
#: Name of the marker written into an unpacked archive's directory.
EXTRACTED_MARKER = ".hcp-repro-extracted"
FIELDS = ("name", "version", "url", "sha256", "size", "filename", "licence", "source", "use")
SCHEMES = ("https://", "http://", "file://")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]*")
_CHUNK = 1 << 20

#: Opens a request and returns a readable response (``urllib.request.urlopen``'s shape).
Opener = Callable[..., IO[bytes]]


class FetchError(RuntimeError):
    """A dataset could not be fetched (network, manifest or archive problem)."""


class ChecksumMismatch(FetchError):
    """A download or a cached file does not match its pinned size or sha256."""


@dataclass(frozen=True, slots=True)
class Dataset:
    """One pinned dataset archive."""

    name: str
    version: str
    url: str
    sha256: str
    size: int
    filename: str
    licence: str
    source: str
    use: str


@dataclass(frozen=True, slots=True)
class FetchResult:
    dataset: Dataset
    archive: Path
    downloaded: bool
    extracted: Path | None
    unpacked: bool


def _dataset(entry: object, where: str) -> Dataset:
    if not isinstance(entry, dict) or set(entry) != set(FIELDS):
        raise FetchError(f"{where}: expected exactly the fields {list(FIELDS)}")
    values: dict[str, Any] = dict(entry)
    for key in FIELDS:
        value = values[key]
        if key == "size":
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise FetchError(f"{where}: size must be a positive integer")
        elif not isinstance(value, str) or not value:
            raise FetchError(f"{where}: {key} must be a non-empty string")
    if not _NAME.fullmatch(values["name"]):
        raise FetchError(f"{where}: name {values['name']!r} is not a plain lower-case name")
    if not _SHA256.fullmatch(values["sha256"]):
        raise FetchError(f"{where}: sha256 must be 64 lower-case hex digits")
    if not values["url"].startswith(SCHEMES):
        raise FetchError(f"{where}: url must start with one of {list(SCHEMES)}")
    filename = values["filename"]
    if PurePosixPath(filename).name != filename or filename in (".", "..") or "\\" in filename:
        raise FetchError(f"{where}: filename must be a bare file name")
    if not filename.endswith((".tar.gz", ".tgz")):
        raise FetchError(f"{where}: only .tar.gz archives are supported")
    return Dataset(**values)


def load_manifest(path: Path) -> list[Dataset]:
    """The datasets pinned in ``path``; raises :class:`FetchError` on a malformed manifest."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise FetchError(f"cannot read the dataset manifest {path}: {error}") from error
    if not isinstance(data, dict) or data.get("format") != MANIFEST_FORMAT:
        raise FetchError(f"{path} is not a {MANIFEST_FORMAT} manifest")
    entries = data.get("datasets")
    if not isinstance(entries, list) or not entries:
        raise FetchError(f"{path}: datasets must be a non-empty list")
    datasets = [_dataset(e, f"{path} dataset {i}") for i, e in enumerate(entries)]
    names = [d.name for d in datasets]
    if len(set(names)) != len(names):
        raise FetchError(f"{path}: dataset names repeat")
    return datasets


def _download(dataset: Dataset, target: Path, opener: Opener, timeout_s: float) -> None:
    partial = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    size = 0
    request = urllib.request.Request(dataset.url, headers={"User-Agent": "hcp-repro"})
    try:
        with opener(request, timeout=timeout_s) as response, partial.open("wb") as out:
            for chunk in iter(lambda: response.read(_CHUNK), b""):
                size += len(chunk)
                if size > dataset.size:
                    break
                digest.update(chunk)
                out.write(chunk)
    except (OSError, ValueError, http.client.HTTPException) as error:
        partial.unlink(missing_ok=True)
        reason = f"{type(error).__name__}: {error}"
        raise FetchError(f"{dataset.name}: download failed: {reason}") from error
    actual = digest.hexdigest()
    if size != dataset.size or actual != dataset.sha256:
        partial.unlink(missing_ok=True)
        got = f"more than {dataset.size} bytes" if size > dataset.size else f"{size} bytes"
        raise ChecksumMismatch(
            f"{dataset.name}: the download ({got}, sha256 {actual}) does not match the pin "
            f"({dataset.size} bytes, sha256 {dataset.sha256}); nothing was kept"
        )
    partial.replace(target)


@dataclass(slots=True)
class _Links:
    """The links and regular files seen so far in an archive, and the paths link targets
    pass through."""

    names: set[tuple[str, ...]]
    passed: set[tuple[str, ...]]
    files: set[tuple[str, ...]]

    def under_link(self, parts: tuple[str, ...]) -> str | None:
        """The earlier link that ``parts`` lies under or names, if any."""
        for end in range(1, len(parts) + 1):
            if parts[:end] in self.names:
                return "/".join(parts[:end])
        return None

    def walk(self, start: tuple[str, ...], steps: tuple[str, ...]) -> bool:
        """Follow ``steps`` from ``start``; False when it leaves the tree or crosses a link."""
        here = list(start)
        crossed: set[tuple[str, ...]] = set()
        for step in steps:
            if step == ".":
                continue
            if tuple(here) in self.names:
                return False
            crossed.add(tuple(here))
            if step == "..":
                if not here:
                    return False
                here.pop()
            else:
                here.append(step)
        self.passed |= crossed
        return True


def _check_member(member: tarfile.TarInfo, dest: Path, links: _Links) -> None:
    """Refuse a member that could land outside ``dest``; ``links`` collects the earlier links.

    Checking each link's text alone is not enough: a later member can reach out through a
    link made by an earlier one (``d/l -> ..`` then ``d/l/x``). So no member may lie under,
    or reuse the name of, an earlier symlink or hard link; a link target may not pass through
    an earlier link; and a link may not be made where an earlier link's target passes.
    A hard link must name an earlier regular-file member that is not, and is not under, a
    link: a hard link to a symlink would copy the symlink to another folder, where its
    relative text can point out, and extraction then changes the mode of what it points at."""
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts:
        raise FetchError(f"archive member {member.name!r} escapes the target directory")
    if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
        raise FetchError(f"archive member {member.name!r} is not a file, directory or link")
    parts = path.parts
    earlier = links.under_link(parts)
    if earlier is not None:
        raise FetchError(
            f"archive member {member.name!r} lies under or replaces the earlier link {earlier!r}"
        )
    if member.islnk():
        target = PurePosixPath(member.linkname)
        if (
            target.is_absolute()
            or ".." in target.parts
            or target.parts not in links.files
            or links.under_link(target.parts) is not None
        ):
            raise FetchError(
                f"archive hard link {member.name!r} does not name an earlier regular file"
            )
    if member.isfile():
        links.files.add(parts)
    elif member.issym() or member.islnk():
        target = PurePosixPath(member.linkname)
        start = parts[:-1] if member.issym() else ()
        base = dest / path.parent if member.issym() else dest
        resolved = (base / member.linkname).resolve()
        if (
            target.is_absolute()
            or parts in links.passed
            or not links.walk(start, target.parts)
            or not resolved.is_relative_to(dest.resolve())
        ):
            raise FetchError(f"archive link {member.name!r} points outside the target directory")
        links.names.add(parts)


def unpack(archive: Path, dest: Path, sha256: str) -> bool:
    """Unpack ``archive`` into ``dest`` unless ``dest`` already holds it; True when unpacked.

    ``dest`` is replaced when its marker is missing or names another archive. On every
    Python version, members that could land outside ``dest`` (absolute paths, ``..``, links
    pointing out, members placed under or reusing the name of an earlier link, link targets
    passing through an earlier link, links where an earlier target passes, hard links to
    anything but an earlier regular file) are refused before anything is written. These
    checks compare names exactly, which a case-insensitive file system can defeat, so:
    where ``tarfile`` has the ``data`` extraction filter (3.11.4 and later) it is applied as
    well, and where it does not, an archive holding any symlink or hard link is refused."""
    marker = dest / EXTRACTED_MARKER
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == sha256:
        return False
    partial = dest.with_name(dest.name + ".part")
    for stale in (partial, dest):
        if stale.exists():
            shutil.rmtree(stale)
    partial.mkdir(parents=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            filtered = hasattr(tarfile, "data_filter")
            links = _Links(set(), set(), set())
            for member in members:
                if not filtered and (member.issym() or member.islnk()):
                    raise FetchError(
                        f"archive member {member.name!r} is a link; unpacking an archive with "
                        "links needs a Python whose tarfile has extraction filters (3.11.4 "
                        "or later)"
                    )
                _check_member(member, partial, links)
            if filtered:
                tar.extractall(partial, members=members, filter="data")
            else:  # Python 3.11 before 3.11.4: no links, every member checked above
                tar.extractall(partial, members=members)
    except FetchError:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    except (OSError, tarfile.TarError) as error:
        shutil.rmtree(partial, ignore_errors=True)
        raise FetchError(f"cannot unpack {archive.name}: {error}") from error
    (partial / EXTRACTED_MARKER).write_text(sha256 + "\n", encoding="utf-8")
    partial.replace(dest)
    return True


def fetch(
    dataset: Dataset,
    cache: Path,
    *,
    extract: bool = True,
    opener: Opener = urllib.request.urlopen,
    timeout_s: float = 600.0,
) -> FetchResult:
    """Download (or reuse) and check one dataset, then unpack it; see the module docstring."""
    folder = cache / dataset.name
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / dataset.filename
    downloaded = False
    if archive.exists():
        actual = sha256_file(archive)
        if actual != dataset.sha256:
            raise ChecksumMismatch(
                f"{dataset.name}: the cached {archive.name} has sha256 {actual}, but the pin is "
                f"{dataset.sha256}; refusing to use or replace it (delete it to fetch again)"
            )
    else:
        _download(dataset, archive, opener, timeout_s)
        downloaded = True
    extracted = folder / "src" if extract else None
    unpacked = unpack(archive, extracted, dataset.sha256) if extracted is not None else False
    return FetchResult(dataset, archive, downloaded, extracted, unpacked)


def select(datasets: Sequence[Dataset], names: Sequence[str]) -> list[Dataset]:
    """The datasets named in ``names`` (all when empty); raises on an unknown name."""
    if not names:
        return list(datasets)
    known = {d.name: d for d in datasets}
    unknown = [n for n in names if n not in known]
    if unknown:
        raise FetchError(f"unknown dataset(s) {unknown}; the manifest has {sorted(known)}")
    return [known[n] for n in names]


__all__ = [
    "EXTRACTED_MARKER",
    "MANIFEST_FORMAT",
    "ChecksumMismatch",
    "Dataset",
    "FetchError",
    "FetchResult",
    "fetch",
    "load_manifest",
    "select",
    "unpack",
]
