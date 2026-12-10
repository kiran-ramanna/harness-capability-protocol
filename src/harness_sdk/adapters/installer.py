"""Shared installer pieces: pinned downloads, hash checks, package data, launch specs.

Each harness subpackage provides the same four functions:

* ``install_harness(root)`` installs the pinned harness under ``root`` and returns the
  harness root, refusing a download whose hash differs from the pin;
* ``install(harness_root, home, *, model_url, decide_url)`` writes the harness's config
  under ``home`` and, when ``decide_url`` is given, places and registers the adapter
  (with ``decide_url=None`` the harness is configured stock, with no adapter);
* ``launch(harness_root, home, prompt, *, workdir, decide_url)`` returns the
  :class:`Launch` (argument vector and environment) for one non-interactive turn;
* ``PIN``, the :class:`HarnessPin`.

The environment of a launch is built from scratch: ``HOME`` is the harness home, so a
harness never reads or writes the operator's real home directory.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

#: The API key every harness is configured with. The shim ignores it; it is not a secret.
DUMMY_API_KEY = "local-adapter-gateway"

#: The model name the harness asks the shim for.
DEFAULT_MODEL = "scripted"

#: Environment variables a launch inherits from the operator, when set.
INHERITED_ENV = ("PATH", "LANG", "LC_ALL", "TMPDIR", "TZ", "SSL_CERT_FILE")


class PinError(RuntimeError):
    """A download or an install does not match its pin."""


@dataclass(frozen=True, slots=True)
class HarnessPin:
    """One pinned harness release."""

    harness: str
    version: str
    url: str
    sha256: str = ""
    commit: str = ""
    integrity: str = ""


@dataclass(frozen=True, slots=True)
class Launch:
    """How to run a harness for one turn: argument vector, environment, working directory."""

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(pin: HarnessPin, directory: Path, *, filename: str | None = None) -> Path:
    """Download ``pin.url`` into ``directory`` (reusing a verified copy) and check its hash."""
    if not pin.sha256:
        raise PinError(f"{pin.harness} {pin.version} has no sha256 pin")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (filename or pin.url.rsplit("/", 1)[-1])
    if not target.exists() or sha256_file(target) != pin.sha256:
        partial = target.with_name(target.name + ".part")
        with urllib.request.urlopen(pin.url, timeout=600) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        partial.replace(target)
    actual = sha256_file(target)
    if actual != pin.sha256:
        target.unlink()
        raise PinError(f"{target.name}: sha256 {actual} does not match the pin {pin.sha256}")
    return target


def adapter_source(harness: str, *parts: str) -> Traversable:
    """A file or directory shipped with a harness subpackage."""
    return resources.files(f"harness_sdk.adapters.{harness}").joinpath(*parts)


def place(source: Traversable, target: Path) -> Path:
    """Copy a shipped file or directory to ``target``, replacing what is there."""
    if target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        target.mkdir()
        for child in source.iterdir():
            if child.name == "__pycache__":
                continue
            place(child, target / child.name)
    else:
        target.write_bytes(source.read_bytes())
    return target


def base_env(home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """A launch environment: the inherited basics, ``HOME`` set to ``home``, plus ``extra``."""
    env = {k: os.environ[k] for k in INHERITED_ENV if os.environ.get(k)}
    env.update(HOME=str(home), NO_COLOR="1")
    env.update(extra or {})
    return env


__all__ = [
    "DEFAULT_MODEL",
    "DUMMY_API_KEY",
    "INHERITED_ENV",
    "HarnessPin",
    "Launch",
    "PinError",
    "adapter_source",
    "base_env",
    "fetch",
    "place",
    "sha256_file",
]
