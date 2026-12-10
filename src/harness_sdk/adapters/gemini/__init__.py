"""Gemini CLI adapter: a ``BeforeTool`` / ``AfterTool`` command hook.

Pinned to Gemini CLI ``0.71.1`` (npm ``@google/gemini-cli@0.71.1``, its sha512 integrity
read back from the lockfile; package install scripts are not run). :func:`install` writes
``$GEMINI_CLI_HOME/.gemini/settings.json``: API-key auth (a dummy key; the shim is the
base URL), folder trust off so ``--yolo`` holds, usage statistics and auto-update off and,
when bound, the hook registered for both events. The hook fails closed by hand (exit 2)
because Gemini CLI lets a call through when a hook crashes or times out; its internal
deadline (20 s) is below :data:`HOOK_TIMEOUT_MS`. Gemini CLI's hook payload has no call
id, so the hook recovers the model's id from the session transcript.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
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

HARNESS = "gemini"
#: Whether an after_tool deny or rewrite changes what the model sees. Gemini CLI: yes, an
#: AfterTool block hands the model the hook's reason in place of the result.
AFTER_ENFORCED = True

PACKAGE = "@google/gemini-cli"
PIN = HarnessPin(
    harness=HARNESS,
    version="0.71.1",
    url="https://registry.npmjs.org/@google/gemini-cli/-/gemini-cli-0.71.1.tgz",
    integrity=(
        "sha512-FYDTjU+9BFPYKBcFS3vCjJol8pFyV0iHVigUNr2wZqk4vYNFgacGB5ubyrySFGM5jWxCK+1EFdcDJiEQ"
        "jNomaw=="
    ),
)
HOOK_FILE = "hcp_gemini_hook.py"
HOOK_EVENTS = ("BeforeTool", "AfterTool")
#: Gemini CLI's own timeout for the hook, in milliseconds; the hook's deadline is 20 s.
HOOK_TIMEOUT_MS = 60_000
BASE_URL_FILE = "base-url"


def package_dir(harness_root: Path) -> Path:
    return harness_root / "node_modules" / "@google" / "gemini-cli"


def install_harness(root: Path, *, npm: str = "npm") -> Path:
    """``npm install @google/gemini-cli@<pin>`` under ``root``, scripts off; returns ``root``."""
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
            f"{PACKAGE}@{PIN.version}",
        ],
        check=True,
        timeout=1800,
    )
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    entry = lock.get("packages", {}).get(f"node_modules/{PACKAGE}", {})
    if entry.get("version") != PIN.version or entry.get("integrity") != PIN.integrity:
        raise PinError(
            f"{PACKAGE} installed as {entry.get('version')!r} with integrity "
            f"{entry.get('integrity')!r}, not the pin"
        )
    return root


def gemini_home(home: Path) -> Path:
    """``$GEMINI_CLI_HOME``; Gemini CLI keeps its settings and state in ``.gemini`` below it."""
    return home / "gemini"


def state_dir(home: Path) -> Path:
    """Where the hook keeps its per-session call ids."""
    return gemini_home(home) / "hcp-state"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    python: str = sys.executable,
) -> Path:
    """Write Gemini CLI's settings under ``home``; when bound, place and register the hook."""
    del harness_root  # the package needs no per-run change; the hook reads the URL from the env
    gh = gemini_home(home) / ".gemini"
    gh.mkdir(parents=True, exist_ok=True)
    # The base URL is an environment variable; launch() reads it back from here.
    (gemini_home(home) / BASE_URL_FILE).write_text(base_url(model_url) + "\n", encoding="utf-8")
    settings: dict[str, object] = {
        "security": {"auth": {"selectedType": "gemini-api-key"}, "folderTrust": {"enabled": False}},
        "privacy": {"usageStatisticsEnabled": False},
        "general": {"enableAutoUpdate": False, "enableAutoUpdateNotification": False},
    }
    if decide_url is not None:
        hook = gh / "hooks" / HOOK_FILE
        place(adapter_source(HARNESS, HOOK_FILE), hook)
        settings["hooks"] = {
            event: [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": shlex.join([python, str(hook), event]),
                            "timeout": HOOK_TIMEOUT_MS,
                        }
                    ],
                }
            ]
            for event in HOOK_EVENTS
        }
    (gh / "settings.json").write_text(json.dumps(settings, indent=1), encoding="utf-8")
    return gh


def base_url(model_url: str) -> str:
    """Gemini CLI appends ``/v1beta/models/...`` to its base URL, so drop a trailing ``/v1``."""
    url = model_url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
    node: str = "node",
) -> Launch:
    """``gemini -p`` for one turn, with ``--yolo`` so no approval prompt is in the way."""
    gh = gemini_home(home)
    model_url = (gh / BASE_URL_FILE).read_text(encoding="utf-8").strip()
    extra = {
        "GEMINI_CLI_HOME": str(gh),
        "XDG_CONFIG_HOME": str(gh / "xdg"),
        "GEMINI_API_KEY": DUMMY_API_KEY,
        "GOOGLE_GEMINI_BASE_URL": model_url,
        "HCP_GEMINI_STATE_DIR": str(state_dir(home)),
    }
    if decide_url:
        extra["HCP_DECIDE_URL"] = decide_url
    argv = (
        node,
        str(package_dir(harness_root) / "bundle" / "gemini.js"),
        "-p",
        prompt,
        "-m",
        DEFAULT_MODEL,
        "--yolo",
        "-o",
        "json",
    )
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "HOOK_EVENTS",
    "HOOK_FILE",
    "HOOK_TIMEOUT_MS",
    "PIN",
    "base_url",
    "gemini_home",
    "install",
    "install_harness",
    "launch",
    "state_dir",
]
