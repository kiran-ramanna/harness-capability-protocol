"""mini-SWE-agent adapter: an execution environment that decides every action.

Pinned to mini-SWE-agent ``2.4.6`` (the PyPI wheel, sha256 checked, installed into a
virtual environment by ``uv``; the dependencies are resolved by ``uv`` and are not
hash-pinned). mini-SWE-agent has no hook API; its one tool is ``bash``, and every action
goes through the environment's ``execute``. The ``mini`` command loads an environment
class by dotted path (``--environment-class``), so the adapter binds by composition, not
by patching: ``hcp_mini_env.HcpEnvironment`` is the stock ``LocalEnvironment`` with a
decision before and after each action. :func:`install` writes the run config (the shim
as an OpenAI-compatible model through LiteLLM, yolo mode, no exit prompt, the run ends at
the model's first reply without a tool call) and, when bound, places the environment
next to it. The environment fails closed by hand with its own deadline (20 s), because
mini-SWE-agent has no hook timeout.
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

HARNESS = "mini_swe_agent"
#: Whether an after_tool deny or rewrite changes what the model sees. mini-SWE-agent:
#: yes, the model is handed the observation built from the output ``execute`` returns.
AFTER_ENFORCED = True

PIN = HarnessPin(
    harness=HARNESS,
    version="2.4.6",
    url=(
        "https://files.pythonhosted.org/packages/a2/00/"
        "a2f454775f69f540ab529c5f5e35d672f6491f0e6edab7cb196a0d2a0e2e/"
        "mini_swe_agent-2.4.6-py3-none-any.whl"
    ),
    sha256="a35463c553ac825c7773b03cfa69cd44958e3af20155dcc5711fdf9e4c67cd54",
)
ENV_FILE = "hcp_mini_env.py"
ENV_CLASS = "hcp_mini_env.HcpEnvironment"
_VERSION_CHECK = "import importlib.metadata as m; print(m.version('mini-swe-agent'))"
#: Model calls per run, at most (a guard against a model that never stops).
STEP_LIMIT = 40


def python(harness_root: Path) -> Path:
    return harness_root / "venv" / "bin" / "python"


def install_harness(
    root: Path, *, downloads: Path | None = None, uv: str = "uv", interpreter: str = sys.executable
) -> Path:
    """Install the pinned wheel into ``root/venv``; returns ``root``."""
    wheel = fetch(PIN, downloads or root / "downloads")
    venv = root / "venv"
    if venv.exists():
        shutil.rmtree(venv)
    subprocess.run([uv, "venv", "-q", str(venv), "--python", interpreter], check=True, timeout=600)
    requirement = f"mini-swe-agent @ {wheel.resolve().as_uri()}"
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
        raise PinError(f"mini-swe-agent installed as {version!r}, not {PIN.version}")
    return root


def mini_home(home: Path) -> Path:
    return home / "mini-swe-agent"


def install(
    harness_root: Path,
    home: Path,
    *,
    model_url: str,
    decide_url: str | None,
    model: str = DEFAULT_MODEL,
) -> Path:
    """Write the run config under ``home``; when bound, place the environment class."""
    del harness_root  # the venv needs no per-run change; the class reads the URL from the env
    mh = mini_home(home)
    (mh / "config").mkdir(parents=True, exist_ok=True)
    env_file = mh / ENV_FILE
    if decide_url is not None:
        place(adapter_source(HARNESS, ENV_FILE), env_file)
    elif env_file.exists():
        env_file.unlink()
    config = {
        "agent": {
            "mode": "yolo",
            "confirm_exit": False,
            "step_limit": STEP_LIMIT,
            "cost_limit": 0,
            "max_consecutive_format_errors": 1,
        },
        "environment": {"environment_class": ENV_CLASS if decide_url is not None else "local"},
        "model": {
            "model_name": f"openai/{model}",
            "cost_tracking": "ignore_errors",
            "model_kwargs": {"api_base": model_url, "api_key": DUMMY_API_KEY, "drop_params": True},
        },
    }
    # JSON is YAML, which is what ``mini -c`` reads.
    (mh / "hcp.yaml").write_text(json.dumps(config, indent=1), encoding="utf-8")
    return mh


def launch(
    harness_root: Path,
    home: Path,
    prompt: str,
    *,
    workdir: Path,
    decide_url: str | None,
) -> Launch:
    """``mini`` for one task, with the stock config and the run config on top."""
    mh = mini_home(home)
    extra = {
        "MSWEA_CONFIGURED": "true",
        "MSWEA_SILENT_STARTUP": "1",
        "MSWEA_GLOBAL_CONFIG_DIR": str(mh / "config"),
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "PYTHONPATH": str(mh),
    }
    if decide_url:
        extra["HCP_DECIDE_URL"] = decide_url
    mini = harness_root / "venv" / "bin" / "mini"
    argv = (str(mini), "-y", "--exit-immediately", "-c", "mini.yaml", "-c", str(mh / "hcp.yaml"))
    return Launch(argv=(*argv, "-t", prompt), env=base_env(home, extra), cwd=workdir)


__all__ = [
    "AFTER_ENFORCED",
    "ENV_CLASS",
    "ENV_FILE",
    "PIN",
    "STEP_LIMIT",
    "install",
    "install_harness",
    "launch",
    "mini_home",
    "python",
]
