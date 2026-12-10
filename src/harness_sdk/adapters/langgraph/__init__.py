"""LangGraph adapter: a ``wrap_tool_call`` wrapper on the graph's ``ToolNode``.

Pinned to LangGraph ``1.2.24`` (the PyPI wheel, sha256 checked, installed with
``langchain-openai`` ``1.8.5`` into a virtual environment by ``uv``; the dependencies are
resolved by ``uv`` and are not hash-pinned). LangGraph is a library with no tools of its
own, so the adapter ships the program too: ``hcp_langgraph_runner.py`` runs one turn of a
ReAct-style graph (a ``ChatOpenAI`` node on the shim and a ``ToolNode`` with a ``shell``
and a ``write_file`` tool on the host). :func:`install` writes the runner's config and,
when bound, places the wrapper next to it. The wrapper fails closed by hand with its own
deadline (20 s), because LangGraph has no wrapper timeout.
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

HARNESS = "langgraph"
#: Whether an after_tool deny or rewrite changes what the model sees. LangGraph: yes, the
#: model is handed the ``ToolMessage`` the wrapper returns.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="1.2.24",
    url=(
        "https://files.pythonhosted.org/packages/2d/67/"
        "087148694ea5daeb4ebdbf6c02ad642fff0c48ed7c0a189a9fe5e980f221/"
        "langgraph-1.2.24-py3-none-any.whl"
    ),
    sha256="312f9a75c1aa0dde5571da32c5c24b891e726fa9781b835b956ec6d9746fa943",
)
#: The chat-model package the runner uses, by exact version (not hash-pinned).
CHAT_MODEL_REQUIREMENT = "langchain-openai==1.8.5"
HOOK_FILE = "hcp_langgraph_hook.py"
_VERSION_CHECK = "import importlib.metadata as m; print(m.version('langgraph'))"
RUNNER_FILE = "hcp_langgraph_runner.py"


def python(harness_root: Path) -> Path:
    return harness_root / "venv" / "bin" / "python"


def install_harness(
    root: Path, *, downloads: Path | None = None, uv: str = "uv", interpreter: str = sys.executable
) -> Path:
    """Install the pinned wheel and the chat-model package into ``root/venv``; returns ``root``."""
    wheel = fetch(PIN, downloads or root / "downloads")
    venv = root / "venv"
    if venv.exists():
        shutil.rmtree(venv)
    subprocess.run([uv, "venv", "-q", str(venv), "--python", interpreter], check=True, timeout=600)
    requirement = f"langgraph @ {wheel.resolve().as_uri()}"
    subprocess.run(
        [uv, "pip", "install", "-q", "--python", str(python(root))]
        + [requirement, CHAT_MODEL_REQUIREMENT],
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
        raise PinError(f"langgraph installed as {version!r}, not {PIN.version}")
    return root


def langgraph_home(home: Path) -> Path:
    return home / "langgraph"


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
    lg = langgraph_home(home)
    lg.mkdir(parents=True, exist_ok=True)
    place(adapter_source(HARNESS, RUNNER_FILE), lg / RUNNER_FILE)
    hook = lg / HOOK_FILE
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
    (lg / "config.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return lg


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """The runner for one turn, in the harness's virtual environment."""
    lg = langgraph_home(home)
    extra = {"HCP_DECIDE_URL": decide_url} if decide_url else {}
    extra["LANGSMITH_TRACING"] = "false"
    argv = (str(python(harness_root)), str(lg / RUNNER_FILE), str(lg / "config.json"), prompt)
    return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "CHAT_MODEL_REQUIREMENT",
    "HOOK_FILE",
    "PIN",
    "RUNNER_FILE",
    "install",
    "install_harness",
    "launch",
    "python",
    "langgraph_home",
]
