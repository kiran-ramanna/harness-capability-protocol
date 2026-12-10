"""Codex CLI adapter: a ``PreToolUse`` / ``PostToolUse`` command hook.

Pinned to Codex ``rust-v0.159.2`` (the x86_64 musl release binary, sha256 checked).
:func:`install` writes ``$CODEX_HOME/config.toml`` (the shim as a Responses-API
provider, ``approval_policy = "never"``) and, when bound, copies the hook into
``$CODEX_HOME/hooks/`` and registers it in ``$CODEX_HOME/hooks.json`` for both events.
The hook fails closed by hand (exit 2) because Codex lets a call through when a hook
crashes or times out; its internal deadline (20 s) is below :data:`HOOK_TIMEOUT_S`.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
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

HARNESS = "codex"
#: Whether an after_tool deny or rewrite changes what the model sees. Codex: yes, a
#: PostToolUse exit 2 hands the model the allowed content in place of the result.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="0.159.2",
    url=(
        "https://github.com/openai/codex/releases/download/rust-v0.159.2/"
        "codex-x86_64-unknown-linux-musl.tar.gz"
    ),
    sha256="26586b0d246d41a799b0ef8ee1add370f0fb0721b3709340f28db612381616ea",
    commit="ff6aec9",
)
HOOK_FILES = ("hcp_codex_hook.py", "hcp_codex_hook.mjs")
HOOK_EVENTS = ("PreToolUse", "PostToolUse")
#: Codex's own timeout for the hook; the hook's internal deadline is 20 s.
HOOK_TIMEOUT_S = 60
#: Codex features switched off; the shell tool stays on.
FEATURES_OFF = ("view_image", "multi_agent", "image_generation", "apps", "plugins", "tool_suggest")
PROVIDER = "hcpshim"
KEY_ENV = "HCP_SHIM_KEY"
_BINARY = "codex-x86_64-unknown-linux-musl"


def binary(harness_root: Path) -> Path:
    return harness_root / "bin" / "codex"


def install_harness(root: Path, *, downloads: Path | None = None) -> Path:
    """Install the pinned Codex binary under ``root``; returns ``root``."""
    tarball = fetch(PIN, downloads or root / "downloads")
    target = binary(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball) as archive:
        member = archive.getmember(_BINARY)
        source = archive.extractfile(member)
        if source is None:
            raise PinError(f"{tarball.name} has no {_BINARY}")
        target.write_bytes(source.read())
    target.chmod(0o755)
    probe = root / "verify-home"
    probe.mkdir(exist_ok=True)
    version = subprocess.run(
        [str(target), "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        env=base_env(probe, {"CODEX_HOME": str(probe)}),
        check=False,
    ).stdout.strip()
    if version != f"codex-cli {PIN.version}":
        raise PinError(f"{target} reports {version!r}, not codex-cli {PIN.version}")
    return root


def _toml(value: str) -> str:
    return json.dumps(value)  # a JSON string literal is a valid TOML basic string


def codex_home(home: Path) -> Path:
    return home / "codex"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
    python: str = sys.executable,
) -> Path:
    """Write Codex's config under ``home``; when bound, place and register the hook."""
    del harness_root  # the binary needs no per-run change; the hook reads the URL from the env
    ch = codex_home(home)
    ch.mkdir(parents=True, exist_ok=True)
    lines = [
        f"model = {_toml(model)}",
        f"model_provider = {_toml(PROVIDER)}",
        'approval_policy = "never"',
        'web_search = "disabled"',
        "",
        f"[model_providers.{PROVIDER}]",
        'name = "HCP wire shim"',
        f"base_url = {_toml(model_url)}",
        f"env_key = {_toml(KEY_ENV)}",
        'wire_api = "responses"',
        "",
        "[features]",
        *(f"{feature} = false" for feature in FEATURES_OFF),
        "",
    ]
    (ch / "config.toml").write_text("\n".join(lines), encoding="utf-8")
    if decide_url is not None:
        bind(home, python=python)
    else:
        (ch / "hooks.json").unlink(missing_ok=True)
    return ch


def bind(home: Path, *, python: str = sys.executable) -> Path:
    """Place the hook in ``$CODEX_HOME/hooks`` and register it for both tool events."""
    ch = codex_home(home)
    for name in HOOK_FILES:
        place(adapter_source(HARNESS, name), ch / "hooks" / name)
    hook = ch / "hooks" / HOOK_FILES[0]
    hooks = {
        "hooks": {
            event: [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": shlex.join([python, str(hook), event]),
                            "timeout": HOOK_TIMEOUT_S,
                        }
                    ],
                }
            ]
            for event in HOOK_EVENTS
        }
    }
    (ch / "hooks.json").write_text(json.dumps(hooks, indent=1), encoding="utf-8")
    return ch / "hooks.json"


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """``codex exec`` for one turn, without Codex's own sandbox or approval in the way."""
    extra = {"CODEX_HOME": str(codex_home(home)), KEY_ENV: DUMMY_API_KEY}
    if decide_url:
        extra["HCP_DECIDE_URL"] = decide_url
    argv = (
        str(binary(harness_root)),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--dangerously-bypass-hook-trust",
        "-s",
        "danger-full-access",
        "-C",
        str(workdir),
        prompt,
    )
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "FEATURES_OFF",
    "HOOK_EVENTS",
    "HOOK_FILES",
    "HOOK_TIMEOUT_S",
    "PIN",
    "bind",
    "binary",
    "codex_home",
    "install",
    "install_harness",
    "launch",
]
