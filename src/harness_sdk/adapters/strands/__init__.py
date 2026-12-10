"""Strands Agents adapter: a hook provider on ``BeforeToolCallEvent`` / ``AfterToolCallEvent``.

Pinned to Strands Agents ``1.66.0`` (the PyPI wheel, sha256 checked, installed with its
``openai`` extra into a virtual environment by ``uv``; the dependencies are resolved by
``uv`` and are not hash-pinned). Strands is a library, so the adapter ships the program
too: ``hcp_strands_runner.py`` runs one turn of an agent with the Strands vended
``shell`` and ``write`` tools (on the host) and the shim as an OpenAI-compatible model.
:func:`install` writes the runner's config and, when bound, places the hook provider
next to it. The hook fails closed by hand with its own deadline (20 s), because Strands
has no hook timeout and lets a hook's exception propagate.
"""

from __future__ import annotations

import json
import shutil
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
    fetch,
    place,
)

HARNESS = "strands"
#: Whether an after_tool deny or rewrite changes what the model sees. Strands: yes, the
#: model is handed the ``result`` an AfterToolCallEvent callback leaves in place.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="1.66.0",
    url=(
        "https://files.pythonhosted.org/packages/73/ae/"
        "060464e060fb1e86283bd72a05c0e445b63a25b0d7b954c7a925f1936ddb/"
        "strands_agents-1.66.0-py3-none-any.whl"
    ),
    sha256="2d270a2bc54e5f26de17b23d776a8b9b484b55295c724659944fd50d2807dfda",
)
HOOK_FILE = "hcp_strands_hook.py"
_VERSION_CHECK = "import importlib.metadata as m; print(m.version('strands-agents'))"
RUNNER_FILE = "hcp_strands_runner.py"


def python(harness_root: Path) -> Path:
    return harness_root / "venv" / "bin" / "python"


def install_harness(
    root: Path, *, downloads: Path | None = None, uv: str = "uv", interpreter: str = sys.executable
) -> Path:
    """Install the pinned wheel and its ``openai`` extra into ``root/venv``; returns ``root``."""
    wheel = fetch(PIN, downloads or root / "downloads")
    venv = root / "venv"
    if venv.exists():
        shutil.rmtree(venv)
    subprocess.run([uv, "venv", "-q", str(venv), "--python", interpreter], check=True, timeout=600)
    requirement = f"strands-agents[openai] @ {wheel.resolve().as_uri()}"
    subprocess.run(
        [uv, "pip", "install", "-q", "--python", str(python(root)), requirement],
        check=True,
        timeout=1800,
    )
    version = subprocess.run(
        [str(python(root)), "-c", _VERSION_CHECK],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    ).stdout.strip()
    if version != PIN.version:
        raise PinError(f"strands-agents installed as {version!r}, not {PIN.version}")
    return root


def strands_home(home: Path) -> Path:
    return home / "strands"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
) -> Path:
    """Place the runner and write its config under ``home``; when bound, place the hook."""
    del harness_root  # the venv needs no per-run change; the hook reads the URL from the env
    sh = strands_home(home)
    sh.mkdir(parents=True, exist_ok=True)
    place(adapter_source(HARNESS, RUNNER_FILE), sh / RUNNER_FILE)
    hook = sh / HOOK_FILE
    if decide_url is not None:
        place(adapter_source(HARNESS, HOOK_FILE), hook)
    elif hook.exists():
        hook.unlink()
    config = {
        "model_url": model_url,
        "model": model,
        "api_key": DUMMY_API_KEY,
        "bound": decide_url is not None,
    }
    (sh / "config.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return sh


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """The runner for one turn, in the harness's virtual environment."""
    sh = strands_home(home)
    extra = {"HCP_DECIDE_URL": decide_url} if decide_url else {}
    extra["OTEL_SDK_DISABLED"] = "true"
    argv = (str(python(harness_root)), str(sh / RUNNER_FILE), str(sh / "config.json"), prompt)
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "HOOK_FILE",
    "PIN",
    "RUNNER_FILE",
    "install",
    "install_harness",
    "launch",
    "python",
    "strands_home",
]
