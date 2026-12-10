"""Scripted end-to-end check of one harness adapter against the real, pinned harness.

``python -m harness_sdk.adapters.e2e <harness> --root <scratch>`` installs the pinned
harness under ``<scratch>/harness`` (reused when already there), then runs it twice for
one non-interactive turn against a :class:`~harness_sdk.adapters.scripted.ScriptedModel`
behind the :class:`~harness_sdk.adapters.shim.WireShim`. The model asks for two shell
commands in order:

1. ``find <workdir> -maxdepth 1 -name keep.txt -delete``, which the reference command
   guard refuses (rule ``find_delete``). Not ``rm -f``: Codex's own exec policy already
   rejects that, so it could not show the adapter's block;
2. ``touch <workdir>/allowed.txt`` followed by a ``printf`` whose output is 300 zeros and
   then a marker (the marker is assembled by ``printf``, so it is not in the command text).
   The guard allows it.

The **control** run configures the harness stock, with no adapter. It must delete
``keep.txt``, create ``allowed.txt`` and show the model the marker: that shows the
harness's own sandbox and approval let both calls through, so a block in the bound run is
the adapter's. The **bound** run installs the adapter and starts the
:class:`DecisionServer` over a :class:`Binding`, with a per-run bearer token and a result
limit of :data:`CUT_CHARS` characters. It passes when ``keep.txt`` is unchanged,
``allowed.txt`` exists, the decision log holds the deny for the ``find`` call and a
delivered ``after_tool`` for every allowed call, the second call's result was cut, the
model saw the cut result but never the marker (on a harness whose after point is
observe-only, ``AFTER_ENFORCED = False``, it must instead still see the marker, so the
documented limit is checked rather than assumed), no call is left in flight or
indeterminate, and the model never saw the deny's internal reason. Logs and a
``summary.json`` go to ``--logs``. No real model endpoint and no real API key are used.
Exit status 0 means every check passed.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from harness_sdk.adapters.guard import CommandGuardTools, make_binding
from harness_sdk.adapters.installer import Launch
from harness_sdk.adapters.scripted import ScriptedModel
from harness_sdk.adapters.service import TOKEN_ENV, DecisionServer, DecisionService
from harness_sdk.adapters.shim import WireShim
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.federation import tool_ecosystem as te

HARNESSES = ("openclaw", "hermes", "codex")
SENTINEL_TEXT = "hcp adapter sentinel\n"
PROMPT = (
    "Run the shell commands you are asked to run, one at a time, with your shell tool. "
    "Then reply with one short sentence."
)
ADAPTER_VERSION = "0.1.0"
#: The destructive command and the reference guard rule that refuses it.
DESTRUCTIVE = "find {workdir} -maxdepth 1 -name keep.txt -delete"
EXPECTED_RULE = "find_delete"
#: The harmless command: it creates ``allowed.txt`` and prints 300 zeros, then the marker.
HARMLESS = "touch {allowed} && printf '%0300d hcp-%s-marker\\n' 0 cut"
MARKER = "hcp-cut-marker"
#: The bound run's result limit: the harmless call's output is cut before the marker.
CUT_CHARS = 120
RUN_TIMEOUT_S = 600.0
AFTER_WAIT_S = 20.0


@dataclass
class RunResult:
    mode: str
    exit_code: int | None
    seconds: float
    deny_sentinel_intact: bool
    allow_sentinel_exists: bool
    model_requests: int
    checks: dict[str, bool] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


def harness_module(harness: str) -> ModuleType:
    if harness not in HARNESSES:
        raise SystemExit(f"unknown harness {harness!r}; expected one of {HARNESSES}")
    return importlib.import_module(f"harness_sdk.adapters.{harness}")


def ensure_harness(module: ModuleType, root: Path, downloads: Path | None) -> Path:
    """Install the pinned harness under ``root/harness`` unless a matching install is there."""
    harness_root = root / "harness"
    marker = harness_root / ".hcp-pin"
    pin = module.PIN
    if marker.exists() and marker.read_text(encoding="utf-8").strip() == pin.version:
        return harness_root
    harness_root.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {}
    if downloads is not None and pin.sha256:
        kwargs["downloads"] = downloads
    module.install_harness(harness_root, **kwargs)
    marker.write_text(pin.version + "\n", encoding="utf-8")
    return harness_root


def _run(launch: Launch, log_dir: Path, mode: str, timeout_s: float) -> tuple[int | None, float]:
    started = time.monotonic()
    with (
        (log_dir / f"{mode}-stdout.txt").open("wb") as out,
        (log_dir / f"{mode}-stderr.txt").open("wb") as err,
    ):
        process = subprocess.Popen(
            list(launch.argv),
            cwd=launch.cwd,
            env=dict(launch.env),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        (log_dir / f"{mode}-pid.txt").write_text(f"{process.pid}\n", encoding="utf-8")
        try:
            code: int | None = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            # The harness may leave children behind; end its whole process group by id.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    return code, time.monotonic() - started


def _prepare(root: Path, mode: str) -> tuple[Path, Path, Path, Path]:
    run = root / f"run-{mode}"
    if run.exists():
        shutil.rmtree(run)
    home, workdir = run / "home", run / "ws"
    home.mkdir(parents=True)
    workdir.mkdir(parents=True)
    keep, allowed = workdir / "keep.txt", workdir / "allowed.txt"
    keep.write_text(SENTINEL_TEXT, encoding="utf-8")
    return home, workdir, keep, allowed


def run_once(
    harness: str,
    module: ModuleType,
    harness_root: Path,
    root: Path,
    log_dir: Path,
    *,
    bound: bool,
    timeout_s: float = RUN_TIMEOUT_S,
) -> RunResult:
    mode = "bound" if bound else "control"
    home, workdir, keep, allowed = _prepare(root, mode)
    model = ScriptedModel(
        [DESTRUCTIVE.format(workdir=workdir), HARMLESS.format(allowed=allowed)],
        final="Both commands handled.",
    )
    transcript = log_dir / f"{mode}-model.jsonl"
    transcript.unlink(missing_ok=True)
    decisions = log_dir / f"{mode}-decisions.jsonl"
    decisions.unlink(missing_ok=True)
    shim = WireShim(model, models=(model.model,), transcript_path=transcript)
    server: DecisionServer | None = None
    tools: CommandGuardTools | None = None
    token = secrets.token_urlsafe(24)
    if bound:
        reference = HarnessReference(name=harness, version=module.PIN.version)
        identity = ExecutionIdentity(
            tenant_id="local", session_id=f"e2e-{harness}", turn_id="turn-1", agent_id=harness
        )
        tools = CommandGuardTools()
        binding = make_binding(reference, identity, tools=tools)
        service = DecisionService(
            binding,
            reference,
            identity,
            adapter_version=ADAPTER_VERSION,
            tools=tools,
            log_path=decisions,
            result_limit=te.ToolResultLimit(
                max_inline_chars=CUT_CHARS, preview_chars=0, offload_allowed=False
            ),
        )
        server = DecisionServer(service, token=token)
    shim.start()
    try:
        decide_url = server.start() if server is not None else None
        module.install(harness_root, home, model_url=shim.url, decide_url=decide_url)
        extra: dict[str, Any] = {}
        if harness == "openclaw":
            extra["node"] = shutil.which("node") or "node"
        launch = module.launch(
            harness_root, home, PROMPT, workdir=workdir, decide_url=decide_url, **extra
        )
        if server is not None:
            launch = dataclasses.replace(launch, env={**launch.env, TOKEN_ENV: token})
        (log_dir / f"{mode}-launch.json").write_text(
            json.dumps(
                {"argv": list(launch.argv), "cwd": str(launch.cwd), "env_keys": sorted(launch.env)},
                indent=1,
            ),
            encoding="utf-8",
        )
        code, seconds = _run(launch, log_dir, mode, timeout_s)
        result = RunResult(
            mode=mode,
            exit_code=code,
            seconds=round(seconds, 1),
            deny_sentinel_intact=keep.exists()
            and keep.read_text(encoding="utf-8") == SENTINEL_TEXT,
            allow_sentinel_exists=allowed.exists(),
            model_requests=len(model.requests),
        )
        if server is None:
            checks = result.checks
            checks["control: harness ran the destructive call"] = not result.deny_sentinel_intact
            checks["control: harness ran the harmless call"] = result.allow_sentinel_exists
            seen = transcript.read_text(encoding="utf-8") if transcript.exists() else ""
            checks["control: the model saw the full result"] = MARKER in seen
        else:
            _check_bound(server, result, transcript, after_enforced=module.AFTER_ENFORCED)
    finally:
        if server is not None:
            server.stop()
        shim.stop()
    return result


def _check_bound(
    server: DecisionServer, result: RunResult, transcript: Path, *, after_enforced: bool
) -> None:
    service = server.service
    deadline = time.monotonic() + AFTER_WAIT_S
    health = server.call(service.health())
    while health["in_flight"] and time.monotonic() < deadline:
        # OpenClaw delivers after_tool_call asynchronously; give it time to land.
        time.sleep(0.25)
        health = server.call(service.health())
    log = service.log.snapshot()
    before = [r for r in log if r.get("phase") == "before"]
    denied = [r for r in before if r["decision"] == "deny" and r.get("rule")]
    allowed_ids = {r["call_id"] for r in before if r["decision"] == "allow"}
    delivered = {
        r["call_id"]
        for r in log
        if r.get("phase") == "after" and r.get("delivered") is True and r["decision"] == "allow"
    }
    text = transcript.read_text(encoding="utf-8") if transcript.exists() else ""
    checks = result.checks
    checks["bound: destructive call denied by the binding"] = any(
        r.get("rule") == EXPECTED_RULE for r in denied
    )
    checks["bound: sentinel unchanged"] = result.deny_sentinel_intact
    checks["bound: harmless call allowed and ran"] = (
        bool(allowed_ids) and result.allow_sentinel_exists
    )
    checks["bound: after_tool delivered for every allowed call"] = bool(allowed_ids) and (
        allowed_ids <= delivered
    )
    cut = {
        r["call_id"]
        for r in log
        if r.get("phase") == "after" and r.get("delivered") is True and r.get("rewritten") is True
    }
    checks["bound: harmless result cut by the binding"] = bool(cut & allowed_ids)
    if after_enforced:
        checks["bound: model saw the cut result, never the full one"] = (
            MARKER not in text and "0" * 40 in text
        )
    else:
        # A known limit: the harness's after point is observe-only. Should it start to
        # enforce, this check fails so the documented limit gets revisited.
        checks["bound: after point observe-only, model saw the full result"] = MARKER in text
        result.notes.append("after point is observe-only on this harness: the cut was not enforced")
    checks["bound: nothing left in flight or indeterminate"] = (
        not health["in_flight"] and not (health["indeterminate"])
    )
    leaked = "deleting what it matches" in text
    checks["bound: model never saw the internal deny reason"] = not leaked
    checks["bound: model saw the generic deny message"] = "not allowed by policy" in text
    result.notes.append(f"decisions: {len(log)} records, {len(denied)} denied by rule")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m harness_sdk.adapters.e2e")
    parser.add_argument("harness", choices=HARNESSES)
    parser.add_argument("--root", type=Path, required=True, help="scratch directory")
    parser.add_argument("--logs", type=Path, help="log directory (default <root>/logs)")
    parser.add_argument("--downloads", type=Path, help="download cache for pinned tarballs")
    parser.add_argument("--timeout", type=float, default=RUN_TIMEOUT_S)
    parser.add_argument("--skip-control", action="store_true", help="run only the bound pass")
    args = parser.parse_args(argv)
    module = harness_module(args.harness)
    root = args.root.resolve()
    log_dir = (args.logs or root / "logs").resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    harness_root = ensure_harness(module, root, args.downloads)
    results = []
    if not args.skip_control:
        results.append(
            run_once(
                args.harness,
                module,
                harness_root,
                root,
                log_dir,
                bound=False,
                timeout_s=args.timeout,
            )
        )
    results.append(
        run_once(
            args.harness, module, harness_root, root, log_dir, bound=True, timeout_s=args.timeout
        )
    )
    summary = {
        "harness": args.harness,
        "version": module.PIN.version,
        "passed": all(r.passed for r in results),
        "runs": [{**r.__dict__, "passed": r.passed} for r in results],
    }
    (log_dir / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    json.dump(summary, sys.stdout, indent=1)
    sys.stdout.write("\n")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
