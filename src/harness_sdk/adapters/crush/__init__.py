"""Crush adapter: ``PreToolUse`` / ``PostToolUse`` command hooks (the Claude Code contract).

Pinned to Crush ``v0.102.0`` (the linux x86_64 release binary, sha256 checked; Crush is
FSL-1.1-MIT, not OSI-approved). :func:`install` writes ``crush.json`` in the global config
directory: the shim as an OpenAI-compatible provider, provider auto-update and metrics off
and, when bound, the hook registered for ``PreToolUse``, ``PostToolUse`` and
``PostToolUseFailure``. ``crush run`` approves every permission request itself, and Crush
treats a hook that crashes or times out as "no opinion", so the call runs: the hook fails
closed by hand, with its own deadline (20 s) below :data:`HOOK_TIMEOUT_S`. After a failed
call Crush cannot replace what the model sees, only append the hook's reason to it.

Crush fires no tool hook inside a subagent (its hooks docs, "Scope"): only the outer call
to a delegation tool is hooked, so a subagent's shell or write call would run with no
``before_tool`` decision and no ``after_tool`` rewrite. When bound, the adapter therefore
turns delegation off: the config lists :data:`DELEGATION_TOOLS` under
``options.disabled_tools`` (Crush then does not offer them), and the hook blocks any of
them that is still called. The cost is that a bound Crush has no subagents.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

from harness_sdk.adapters.crush.hcp_crush_hook import DELEGATION_REASON, DELEGATION_TOOLS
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

HARNESS = "crush"
#: Whether an after_tool deny or rewrite changes what the model sees. Crush: yes, after a
#: successful call (``updated_output`` replaces the result); not after a failed one.
AFTER_ENFORCED = True
#: After a failed call (``PostToolUseFailure``) Crush only appends the hook's reason to the
#: error the model sees: the after point is observe-only there ([F-6] reports the point).
AFTER_FAILURE_ENFORCED = False

PIN = HarnessPin(
    harness=HARNESS,
    version="0.102.0",
    url=(
        "https://github.com/charmbracelet/crush/releases/download/v0.102.0/"
        "crush_0.102.0_Linux_x86_64.tar.gz"
    ),
    sha256="7930cc14a2dec3a857ddd2070c863c1c5d7edb335d20cdfb65a5b44e62a0ca1e",
)
HOOK_FILE = "hcp_crush_hook.py"
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
#: Crush's own timeout for the hook, in seconds; the hook's deadline is 20 s.
HOOK_TIMEOUT_S = 60
PROVIDER = "hcpshim"
_MEMBER = "crush_0.102.0_Linux_x86_64/crush"


def binary(harness_root: Path) -> Path:
    return harness_root / "bin" / "crush"


def crush_home(home: Path) -> Path:
    return home / "crush"


def _env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    ch = crush_home(home)
    dirs = {
        "XDG_CONFIG_HOME": str(ch / "config"),
        "XDG_DATA_HOME": str(ch / "data"),
        "XDG_CACHE_HOME": str(ch / "cache"),
        "XDG_STATE_HOME": str(ch / "state"),
        "CRUSH_GLOBAL_CONFIG": str(ch / "config"),
        "CRUSH_GLOBAL_DATA": str(ch / "data"),
        "CRUSH_DISABLE_PROVIDER_AUTO_UPDATE": "1",
        "CRUSH_DISABLE_METRICS": "1",
        "DO_NOT_TRACK": "1",
    }
    return base_env(home, {**dirs, **(extra or {})})


def install_harness(root: Path, *, downloads: Path | None = None) -> Path:
    """Install the pinned Crush binary under ``root``; returns ``root``."""
    tarball = fetch(PIN, downloads or root / "downloads")
    target = binary(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball) as archive:
        source = archive.extractfile(archive.getmember(_MEMBER))
        if source is None:
            raise PinError(f"{tarball.name} has no crush binary")
        target.write_bytes(source.read())
    target.chmod(0o755)
    probe = root / "verify-home"
    probe.mkdir(exist_ok=True)
    version = subprocess.run(
        [str(target), "--version"],
        capture_output=True,
        text=True,
        timeout=120,
        env=_env(probe),
        check=False,
    ).stdout.strip()
    if version != f"crush version v{PIN.version}":
        raise PinError(f"{target} reports {version!r}, not v{PIN.version}")
    return root


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
    python: str = sys.executable,
) -> Path:
    """Write Crush's config under ``home``; when bound, place and register the hook."""
    del harness_root  # the binary needs no per-run change; the hook reads the URL from the env
    ch = crush_home(home)
    (ch / "config").mkdir(parents=True, exist_ok=True)
    selected = {"model": model, "provider": PROVIDER}
    options: dict[str, object] = {
        "disable_provider_auto_update": True,
        "disable_default_providers": True,
        "disable_metrics": True,
        "auto_lsp": False,
    }
    config: dict[str, object] = {
        "providers": {
            PROVIDER: {
                "name": "HCP wire shim",
                "type": "openai-compat",
                "base_url": model_url,
                "api_key": DUMMY_API_KEY,
                "models": [
                    {
                        "id": model,
                        "name": model,
                        "context_window": 128000,
                        "default_max_tokens": 4096,
                    }
                ],
            }
        },
        "models": {"large": selected, "small": selected},
        "options": options,
    }
    hook = ch / "hooks" / HOOK_FILE
    if decide_url is not None:
        place(adapter_source(HARNESS, HOOK_FILE), hook)
        options["disabled_tools"] = sorted(DELEGATION_TOOLS)
        config["hooks"] = {
            event: [
                {
                    "name": "hcp",
                    "command": shlex.join([python, str(hook), event]),
                    "timeout": HOOK_TIMEOUT_S,
                }
            ]
            for event in HOOK_EVENTS
        }
    elif hook.exists():
        hook.unlink()
    (ch / "config" / "crush.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return ch


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """``crush run`` for one turn."""
    extra = {"HCP_DECIDE_URL": decide_url} if decide_url else {}
    argv = (str(binary(harness_root)), "run", "--quiet", prompt)
    return Launch(argv=argv, env=_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "AFTER_FAILURE_ENFORCED",
    "DELEGATION_REASON",
    "DELEGATION_TOOLS",
    "HOOK_EVENTS",
    "HOOK_FILE",
    "HOOK_TIMEOUT_S",
    "PIN",
    "PROVIDER",
    "binary",
    "crush_home",
    "install",
    "install_harness",
    "launch",
]
