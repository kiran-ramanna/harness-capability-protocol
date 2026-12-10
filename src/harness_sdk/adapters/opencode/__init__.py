"""OpenCode adapter: a plugin with ``tool.execute.before`` and ``tool.execute.after`` hooks.

Pinned to OpenCode ``v1.19.6`` (the linux x64 release binary, sha256 checked).
:func:`install` writes ``opencode.json`` (the shim as an OpenAI-compatible provider, every
permission allowed, auto-update, sharing and snapshots off) and, when bound, copies the
``hcp-opencode-plugin.js`` plugin under the home and lists it in ``plugin``. OpenCode
awaits a plugin hook with no deadline and fails the call when the hook throws, so the
plugin fails closed by hand with its own deadline (20 s). Models.dev fetches, the project
config and auto-update are switched off in the launch environment.
"""

from __future__ import annotations

import json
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

HARNESS = "opencode"
#: Whether an after_tool deny or rewrite changes what the model sees. OpenCode: yes, the
#: model is handed the ``output`` the after hook leaves in place.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="1.19.6",
    url=(
        "https://github.com/anomalyco/opencode/releases/download/v1.19.6/opencode-linux-x64.tar.gz"
    ),
    sha256="47734e08968b30cc22a0bffb6d9feeed76ad4aa743213a12122040392d09a057",
    commit="f4e363c",
)
PLUGIN_FILE = "hcp-opencode-plugin.js"
PROVIDER = "hcpshim"
#: Environment switches: no models.dev fetch, no project config, no auto-update.
QUIET_ENV = {
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
}


def binary(harness_root: Path) -> Path:
    return harness_root / "bin" / "opencode"


def opencode_home(home: Path) -> Path:
    return home / "opencode"


def _env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    oh = opencode_home(home)
    xdg = {
        "XDG_CONFIG_HOME": str(oh / "config"),
        "XDG_DATA_HOME": str(oh / "data"),
        "XDG_CACHE_HOME": str(oh / "cache"),
        "XDG_STATE_HOME": str(oh / "state"),
        "OPENCODE_CONFIG": str(oh / "opencode.json"),
    }
    return base_env(home, {**xdg, **QUIET_ENV, **(extra or {})})


def install_harness(root: Path, *, downloads: Path | None = None) -> Path:
    """Install the pinned OpenCode binary under ``root``; returns ``root``."""
    tarball = fetch(PIN, downloads or root / "downloads")
    target = binary(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tarball) as archive:
        source = archive.extractfile(archive.getmember("opencode"))
        if source is None:
            raise PinError(f"{tarball.name} has no opencode binary")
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
    if version != PIN.version:
        raise PinError(f"{target} reports {version!r}, not {PIN.version}")
    return root


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
) -> Path:
    """Write OpenCode's config under ``home``; when bound, place and list the plugin."""
    del harness_root  # the binary needs no per-run change; the plugin reads the URL from the env
    oh = opencode_home(home)
    oh.mkdir(parents=True, exist_ok=True)
    config: dict[str, object] = {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{PROVIDER}/{model}",
        "autoupdate": False,
        "share": "disabled",
        "snapshot": False,
        "permission": {"*": "allow"},
        "provider": {
            PROVIDER: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "HCP wire shim",
                "options": {"baseURL": model_url, "apiKey": DUMMY_API_KEY},
                "models": {model: {"name": model, "tool_call": True}},
            }
        },
    }
    plugin = oh / "plugins" / PLUGIN_FILE
    if decide_url is not None:
        place(adapter_source(HARNESS, PLUGIN_FILE), plugin)
        config["plugin"] = [plugin.as_uri()]
    elif plugin.exists():
        plugin.unlink()
    (oh / "opencode.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return oh


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """``opencode run`` for one turn."""
    extra = {"HCP_DECIDE_URL": decide_url} if decide_url else {}
    argv = (str(binary(harness_root)), "run", prompt)
    return Launch(argv=argv, env=_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "PIN",
    "PLUGIN_FILE",
    "QUIET_ENV",
    "binary",
    "install",
    "install_harness",
    "launch",
    "opencode_home",
]
