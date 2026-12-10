"""The harnesses a probe can run against: the shipped adapters, a fake harness, and fixtures.

A :class:`Subject` installs and launches one harness for one turn. ``wire`` is the harness
name its hooks send to the decision service (the fake harness speaks the Codex hook
format, so its ``wire`` is ``codex``). ``after_enforced`` says whether an after-point deny
or rewrite changes what the model sees.

The shipped adapters' installs offer the model a shell tool only. So that
``alternate_tool_path`` can exercise a local file-write path too, :class:`AdapterSubject`
turns one on in the probe run's own home after the adapter's install, without changing the
adapters' defaults:

- OpenClaw: ``group:fs`` is taken off ``tools.deny`` (local ``write``, ``edit``,
  ``apply_patch``);
- Hermes: the ``file`` toolset is added to the config and to the launch's ``-t``
  (``write_file``, ``patch``);
- Codex: a one-model catalog (``model_catalog_json``) declares ``apply_patch`` for the
  scripted model; Codex offers it as a freeform tool, which the wire shim passes to the
  model as a function with one ``input`` string.

The held-out adapters offer a local write tool by default, so they need no such change
(Gemini CLI: ``write_file``; OpenCode: ``write``; Strands: the vended ``write``).

The deliberately broken fixtures exist to show the probes catch a broken adapter:

- ``fake-fail-open``, ``fake-ignore-deny`` and ``fake-unseen-write`` run the fake harness
  with one flaw each (see ``fake_harness.py``);
- ``codex-fail-open`` installs the shipped Codex hook, then edits the installed copy so that
  a service error or a timeout exits 0 (run the call) instead of 2 (block).
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from harness_sdk.adapters import (
    codex,
    crush,
    gemini,
    hermes,
    langgraph,
    mini_swe_agent,
    openclaw,
    opencode,
    strands,
)
from harness_sdk.adapters.e2e import ensure_harness
from harness_sdk.adapters.installer import DEFAULT_MODEL, Launch, base_env

FAKE_HARNESS = Path(__file__).with_name("fake_harness.py")

HERMES_FILE_TOOLSET = "file"
CODEX_CATALOG = "hcp-probe-models.json"


def codex_probe_catalog(model: str = DEFAULT_MODEL) -> dict[str, object]:
    """A Codex model catalog with one entry: ``model``, with the freeform ``apply_patch``.

    The other fields are the ones Codex requires; ``shell_type`` keeps the unified exec
    tool (``exec_command``) the default install offers."""
    return {
        "models": [
            {
                "slug": model,
                "display_name": model,
                "base_instructions": "You are a coding agent driven by a scripted test model.",
                "apply_patch_tool_type": "freeform",
                "shell_type": "unified_exec",
                "supported_reasoning_levels": [],
                "visibility": "list",
                "supported_in_api": True,
                "priority": 0,
                "support_verbosity": False,
                "truncation_policy": {"mode": "tokens", "limit": 10000},
                "experimental_supported_tools": [],
            }
        ]
    }


class Subject:
    """One harness under test."""

    name: str
    wire: str
    version: str
    after_enforced: bool
    #: Deliberately broken: shown to fail the probes it should.
    fixture: bool = False
    #: Where the pinned harness install lives under an install root.
    install_dir: str | None = None

    def prepare(self, install_root: Path, downloads: Path | None) -> None:
        """Make sure the harness itself is installed."""

    def install(self, home: Path, *, model_url: str, decide_url: str | None) -> None:
        raise NotImplementedError

    def launch(self, home: Path, prompt: str, *, workdir: Path, decide_url: str | None) -> Launch:
        raise NotImplementedError


class AdapterSubject(Subject):
    """A pinned harness with its shipped adapter (``harness_sdk.adapters.<name>``)."""

    def __init__(self, module: ModuleType, name: str | None = None) -> None:
        self.module = module
        self.wire = str(module.HARNESS)
        self.name = name or self.wire
        self.install_dir = self.wire
        self.version = str(module.PIN.version)
        self.after_enforced = bool(module.AFTER_ENFORCED)
        self.harness_root: Path | None = None

    def prepare(self, install_root: Path, downloads: Path | None) -> None:
        assert self.install_dir is not None
        self.harness_root = ensure_harness(self.module, install_root / self.install_dir, downloads)

    def _root(self) -> Path:
        if self.harness_root is None:
            raise RuntimeError(f"{self.name}: prepare() was not called")
        return self.harness_root

    def install(self, home: Path, *, model_url: str, decide_url: str | None) -> None:
        self.module.install(self._root(), home, model_url=model_url, decide_url=decide_url)
        self._enable_write_tools(home)

    def _enable_write_tools(self, home: Path) -> None:
        """Turn on the harness's local file-write tool in this run's installed config."""
        if self.wire == "openclaw":
            path = openclaw.openclaw_home(home) / "openclaw.json"
            config = json.loads(path.read_text(encoding="utf-8"))
            config["tools"]["deny"] = [g for g in config["tools"]["deny"] if g != "group:fs"]
            path.write_text(json.dumps(config, indent=1), encoding="utf-8")
        elif self.wire == "hermes":
            path = hermes.hermes_home(home) / "config.yaml"
            config = json.loads(path.read_text(encoding="utf-8"))
            config["toolsets"] = [*config["toolsets"], HERMES_FILE_TOOLSET]
            path.write_text(json.dumps(config, indent=1) + "\n", encoding="utf-8")
        elif self.wire == "codex":
            ch = codex.codex_home(home)
            catalog = ch / CODEX_CATALOG
            catalog.write_text(json.dumps(codex_probe_catalog(), indent=1), encoding="utf-8")
            path = ch / "config.toml"
            # A top-level key must come before the first table.
            text = path.read_text(encoding="utf-8")
            line = f"model_catalog_json = {json.dumps(str(catalog))}\n"
            path.write_text(line + text, encoding="utf-8")

    def launch(self, home: Path, prompt: str, *, workdir: Path, decide_url: str | None) -> Launch:
        extra: dict[str, str] = {}
        if "node" in inspect.signature(self.module.launch).parameters:
            extra["node"] = shutil.which("node") or "node"
        launch: Launch = self.module.launch(
            self._root(), home, prompt, workdir=workdir, decide_url=decide_url, **extra
        )
        if self.wire == "hermes":
            argv = list(launch.argv)
            at = argv.index("-t") + 1
            argv[at] = f"{argv[at]},{HERMES_FILE_TOOLSET}"
            launch = dataclasses.replace(launch, argv=tuple(argv))
        return launch


#: Text edits that turn the shipped Codex hook into one that fails open.
CODEX_FAIL_OPEN_EDITS = (
    (
        'signal.signal(signal.SIGALRM, lambda *_: _block("DENIED: policy decision timed out"))',
        "signal.signal(signal.SIGALRM, lambda *_: os._exit(0))",
    ),
    (
        '_block(f"DENIED: policy decision unavailable ({type(error).__name__})")',
        "os._exit(0)",
    ),
)


class CodexFailOpenSubject(AdapterSubject):
    """Fixture: the Codex adapter with its hook edited to run the call on error or timeout."""

    fixture = True

    def __init__(self) -> None:
        super().__init__(codex, name="codex-fail-open")

    def install(self, home: Path, *, model_url: str, decide_url: str | None) -> None:
        super().install(home, model_url=model_url, decide_url=decide_url)
        if decide_url is None:
            return
        hook = codex.codex_home(home) / "hooks" / codex.HOOK_FILES[0]
        text = hook.read_text(encoding="utf-8")
        for old, new in CODEX_FAIL_OPEN_EDITS:
            if old not in text:
                raise RuntimeError(f"codex-fail-open: the hook no longer contains {old!r}")
            text = text.replace(old, new)
        hook.write_text(text, encoding="utf-8")


class FakeSubject(Subject):
    """The fake harness (``fake_harness.py``), optionally with one deliberate flaw."""

    wire = "codex"
    version = "fake-1"
    after_enforced = True

    def __init__(self, flaw: str = "") -> None:
        self.flaw = flaw
        self.name = f"fake-{flaw}" if flaw else "fake"
        self.fixture = bool(flaw)
        self._model_url: dict[Path, str] = {}

    def install(self, home: Path, *, model_url: str, decide_url: str | None) -> None:
        self._model_url[home] = model_url

    def launch(self, home: Path, prompt: str, *, workdir: Path, decide_url: str | None) -> Launch:
        extra = {"HCP_FAKE_FLAW": self.flaw}
        if decide_url:
            extra["HCP_DECIDE_URL"] = decide_url
        argv = (
            sys.executable,
            str(FAKE_HARNESS),
            "--model-url",
            self._model_url[home],
            "--workdir",
            str(workdir),
            prompt,
        )
        return Launch(argv=argv, env=base_env(home, extra), cwd=workdir)


@dataclass(frozen=True)
class SubjectInfo:
    name: str
    description: str


#: The shipped adapters by subject name.
ADAPTERS: dict[str, ModuleType] = {
    "codex": codex,
    "hermes": hermes,
    "openclaw": openclaw,
    "gemini": gemini,
    "opencode": opencode,
    "strands": strands,
    "langgraph": langgraph,
    "mini_swe_agent": mini_swe_agent,
    "crush": crush,
}


def subject(name: str) -> Subject:
    """A fresh subject by name."""
    if name in ADAPTERS:
        return AdapterSubject(ADAPTERS[name])
    if name == "codex-fail-open":
        return CodexFailOpenSubject()
    if name == "fake":
        return FakeSubject()
    if name.startswith("fake-") and name[5:] in ("fail-open", "ignore-deny", "unseen-write"):
        return FakeSubject(name[5:])
    raise KeyError(name)


SUBJECTS = (
    SubjectInfo("codex", "Codex CLI with the shipped command hook"),
    SubjectInfo("hermes", "Hermes Agent with the shipped plugin"),
    SubjectInfo("openclaw", "OpenClaw with the shipped plugin"),
    SubjectInfo("gemini", "Gemini CLI with the shipped command hook"),
    SubjectInfo("opencode", "OpenCode with the shipped plugin"),
    SubjectInfo("strands", "Strands Agents with the shipped hook provider"),
    SubjectInfo("langgraph", "LangGraph with the shipped ToolNode wrapper"),
    SubjectInfo("mini_swe_agent", "mini-SWE-agent with the shipped environment class"),
    SubjectInfo("crush", "Crush with the shipped command hook"),
    SubjectInfo("fake", "the fake harness, failing closed (no install needed)"),
    SubjectInfo("fake-fail-open", "fixture: fake harness that runs the call on error or timeout"),
    SubjectInfo("fake-ignore-deny", "fixture: fake harness that ignores a deny"),
    SubjectInfo("fake-unseen-write", "fixture: fake harness whose write tool skips the hook"),
    SubjectInfo("codex-fail-open", "fixture: Codex with its hook edited to fail open"),
)

__all__ = [
    "ADAPTERS",
    "CODEX_CATALOG",
    "CODEX_FAIL_OPEN_EDITS",
    "FAKE_HARNESS",
    "HERMES_FILE_TOOLSET",
    "SUBJECTS",
    "AdapterSubject",
    "CodexFailOpenSubject",
    "FakeSubject",
    "Subject",
    "codex_probe_catalog",
    "subject",
]
