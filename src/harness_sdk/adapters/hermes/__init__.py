"""Hermes Agent adapter: a plugin with ``pre_tool_call``, ``post_tool_call`` and
``transform_tool_result`` hooks, and an observe-only ``pre_llm_call`` hook that reports each
user turn to the binding's ``before_model``.

Pinned to Hermes ``v2026.9.24`` (commit ``f97608f``): the tag tarball, sha256 checked and
its commit read back from the archive, installed into its own Python 3.12 virtualenv
with ``uv`` and the ``mcp`` extra. :func:`install` writes ``$HERMES_HOME/config.yaml``
(the shim as a custom chat-completions provider; memory, compression, curator and
auxiliary model calls off) and, when bound, copies the ``hcp_adapter`` plugin into
``$HERMES_HOME/plugins/`` and enables it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path

from harness_sdk.adapters.installer import (
    DEFAULT_MODEL,
    DUMMY_API_KEY,
    HarnessPin,
    Launch,
    PinError,
    adapter_source,
    base_env,
    fetch,
    place,
)

HARNESS = "hermes"
#: Whether an after_tool deny or rewrite changes what the model sees. Hermes: yes,
#: transform_tool_result replaces the result.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="2026.9.24",
    url="https://github.com/NousResearch/hermes-agent/archive/refs/tags/v2026.9.24.tar.gz",
    sha256="15b15ce4e6ec8ea424a081823709d1e17f0943e7b42b59597d24ebb94cbd1742",
    commit="f97608f178d1ffeca59860195ab7da295f7c8e5f",
)
PLUGIN = "hcp_adapter"
#: The one toolset the adapter run offers: Hermes's shell tool.
TOOLSET = "terminal"
_SOURCE = "hermes-agent-2026.9.24"


def hermes_bin(harness_root: Path) -> Path:
    return harness_root / "venv" / "bin" / "hermes"


def install_harness(
    root: Path, *, downloads: Path | None = None, python: str = "3.12", uv: str = "uv"
) -> Path:
    """Install the pinned Hermes under ``root`` (source tree plus ``venv``); returns ``root``."""
    tarball = fetch(PIN, downloads or root / "downloads", filename="hermes-agent-v2026.9.24.tar.gz")
    with tarfile.open(tarball) as archive:
        commit = archive.pax_headers.get("comment", "")
        if commit != PIN.commit:
            raise PinError(f"{tarball.name} is commit {commit!r}, not {PIN.commit}")
        source = root / _SOURCE
        if source.exists():
            shutil.rmtree(source)
        archive.extractall(root, filter="data")
    venv = root / "venv"
    subprocess.run([uv, "venv", "--python", python, str(venv)], check=True, timeout=600)
    subprocess.run(
        [uv, "pip", "install", "--python", str(venv / "bin" / "python"), "-e", f"{source}[mcp]"],
        check=True,
        timeout=1800,
    )
    if not hermes_bin(root).exists():
        raise PinError(f"{hermes_bin(root)} is missing after the install")
    return root


def hermes_home(home: Path) -> Path:
    return home / "hermes"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
) -> Path:
    """Write Hermes's config under ``home``; when bound, place and enable the plugin."""
    del harness_root  # the venv needs no per-run change; the plugin reads the URL from the env
    hh = hermes_home(home)
    hh.mkdir(parents=True, exist_ok=True)
    bound = decide_url is not None
    config = {
        "model": {
            "provider": "custom",
            "default": model,
            "base_url": model_url,
            "api_key": DUMMY_API_KEY,
            "api_mode": "chat_completions",
        },
        "toolsets": [TOOLSET],
        "tools": {"tool_search": {"enabled": "off"}},
        "auxiliary": {
            "title_generation": {"enabled": False},
            "background_review": {"enabled": False},
        },
        "compression": {"enabled": False},
        "curator": {"enabled": False},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        "plugins": {"enabled": [PLUGIN] if bound else []},
    }
    # JSON is valid YAML, so the core package needs no YAML library.
    (hh / "config.yaml").write_text(json.dumps(config, indent=1) + "\n", encoding="utf-8")
    target = hh / "plugins" / PLUGIN
    if bound:
        place(adapter_source(HARNESS, PLUGIN), target)
    elif target.exists():
        shutil.rmtree(target)
    return hh


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """``hermes -z`` for one turn; ``--yolo`` keeps Hermes's own command approval out of it."""
    extra = {"HERMES_HOME": str(hermes_home(home))}
    if decide_url:
        extra["HCP_DECIDE_URL"] = decide_url
    argv = (str(hermes_bin(harness_root)), "--yolo", "-z", prompt, "-t", TOOLSET)
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "PIN",
    "PLUGIN",
    "TOOLSET",
    "hermes_bin",
    "hermes_home",
    "install",
    "install_harness",
    "launch",
]
