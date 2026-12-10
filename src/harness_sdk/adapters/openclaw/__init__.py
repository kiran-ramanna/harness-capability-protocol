"""OpenClaw adapter: a plugin with ``before_tool_call`` and ``after_tool_call`` hooks.

Pinned to OpenClaw ``v2026.9.7`` (npm ``openclaw@2026.9.7``, its sha512 integrity read
back from the lockfile; package install scripts are not run). :func:`install` writes
``openclaw.json`` (the shim as an OpenAI-compatible provider; every built-in tool group
denied except ``group:runtime``, whose ``exec`` runs with ``tools.exec.mode = "full"``;
memory, skills, heartbeat, compaction, Tool Search and workspace bootstrap files off) and,
when bound, copies the ``hcp-adapter`` plugin under the home and registers it through
``plugins.load.paths``. ``skipBootstrap`` also keeps OpenClaw from publishing its
bootstrap files with hard links, which fails on network filesystems (NFS reports an open,
unlinked staging file as a second link).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from harness_sdk.adapters.installer import (
    DEFAULT_MODEL,
    DUMMY_API_KEY,
    HarnessPin,
    Launch,
    PinError,
    adapter_source,
    base_env,
    place,
)

HARNESS = "openclaw"
#: Whether an after_tool deny or rewrite changes what the model sees. OpenClaw: no,
#: after_tool_call is observe-only, and a tool_result_persist replacement did not reach the
#: model in the running turn when probed ([F-6] reports the point).
AFTER_ENFORCED = False

PIN = HarnessPin(
    harness=HARNESS,
    version="2026.9.7",
    url="https://registry.npmjs.org/openclaw/-/openclaw-2026.9.7.tgz",
    commit="c074824a",
    integrity=(
        "sha512-/8N2LnfTFQPvnZizi8qKSFfnLQaPvSG3Cb4xo1YV7b4JhYiUc43ZNRpXJ01bWghLK0Ezk3HVeo/"
        "DGHcIRQwRWA=="
    ),
)
PLUGIN_ID = "hcp-adapter"
PROVIDER = "hcpshim"
#: Built-in tool groups the adapter run denies; ``group:runtime`` (``exec``) stays on.
DENY_GROUPS = (
    "group:fs",
    "group:web",
    "group:ui",
    "group:sessions",
    "group:memory",
    "group:messaging",
    "group:automation",
    "group:media",
    "group:nodes",
)
SESSION_ID = "hcp-adapter-run"


def package_dir(harness_root: Path) -> Path:
    return harness_root / "node_modules" / "openclaw"


def install_harness(root: Path, *, npm: str = "npm") -> Path:
    """``npm install openclaw@<pin>`` under ``root``, scripts off; returns ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            npm,
            "install",
            "--prefix",
            str(root),
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--save-exact",
            f"openclaw@{PIN.version}",
        ],
        check=True,
        timeout=1800,
    )
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    entry = lock.get("packages", {}).get("node_modules/openclaw", {})
    if entry.get("version") != PIN.version or entry.get("integrity") != PIN.integrity:
        raise PinError(
            f"openclaw installed as {entry.get('version')!r} with integrity "
            f"{entry.get('integrity')!r}, not the pin"
        )
    return root


def openclaw_home(home: Path) -> Path:
    return home / "openclaw"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
) -> Path:
    """Write ``openclaw.json`` under ``home``; when bound, place and register the plugin."""
    del harness_root  # plugins load from plugins.load.paths; the package itself is unchanged
    oc = openclaw_home(home)
    (oc / "state").mkdir(parents=True, exist_ok=True)
    limits = {"contextWindow": 128000, "maxTokens": 8192}
    config: dict[str, object] = {
        "models": {
            "mode": "merge",
            "providers": {
                PROVIDER: {
                    "baseUrl": model_url,
                    "apiKey": DUMMY_API_KEY,
                    "api": "openai-completions",
                    "agentRuntime": {"id": "openclaw"},
                    "models": [{"id": model, "name": model, **limits}],
                }
            },
        },
        "agents": {
            "defaults": {
                "model": {"primary": f"{PROVIDER}/{model}"},
                "skills": [],
                "heartbeat": {"every": "0m"},
                "compaction": {"enabled": False, "memoryFlush": {"enabled": False}},
                "skipBootstrap": True,
            }
        },
        "tools": {
            "deny": list(DENY_GROUPS),
            "toolSearch": False,
            "exec": {"mode": "full", "host": "gateway"},
        },
        "plugins": {"slots": {"memory": "none"}},
    }
    plugin = oc / "plugins" / PLUGIN_ID
    if decide_url is not None:
        place(adapter_source(HARNESS, PLUGIN_ID), plugin)
        config["plugins"] = {
            "slots": {"memory": "none"},
            "load": {"paths": [str(plugin)]},
            "entries": {PLUGIN_ID: {"enabled": True}},
        }
    elif plugin.exists():
        shutil.rmtree(plugin)
    (oc / "openclaw.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return oc


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
    node: str = "node",
) -> Launch:
    """``openclaw agent --local`` for one turn, with the prompt in a message file."""
    oc = openclaw_home(home)
    message = oc / "message.md"
    message.write_text(prompt, encoding="utf-8")
    extra = {
        "OPENCLAW_CONFIG_PATH": str(oc / "openclaw.json"),
        "OPENCLAW_STATE_DIR": str(oc / "state"),
        "OPENCLAW_HOME": str(oc),
    }
    if decide_url:
        extra["HCP_DECIDE_URL"] = decide_url
    argv = (
        node,
        str(package_dir(harness_root) / "openclaw.mjs"),
        "agent",
        "--local",
        "--session-id",
        SESSION_ID,
        "--message-file",
        str(message),
        "--json",
        "--timeout",
        "300",
    )
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "DENY_GROUPS",
    "PIN",
    "PLUGIN_ID",
    "install",
    "install_harness",
    "launch",
    "openclaw_home",
    "package_dir",
]
