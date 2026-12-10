"""One probe run: a harness, a scripted model behind the shim, a decision service, an oracle.

:func:`execute` arms the sentinels of a list of :class:`Action` steps, starts the shim over a
:class:`~harness_sdk.conformance.binding.model.ProbeModel` and, depending on ``decide``, a
:class:`DecisionServer` over a :class:`Binding` (``bound``), a service that accepts
connections and never answers (``hang``), an address where nothing listens (``down``), or
nothing (``none``, the stock harness). It runs the harness for one turn, ends its whole
process group by id, and returns the :class:`Evidence`: the oracle's reading of every
sentinel, the decision log, the calls the policy saw, and what the model was shown.
"""

from __future__ import annotations

import dataclasses
import json
import secrets
import shutil
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from harness_sdk.adapters.e2e import _run
from harness_sdk.adapters.guard import CommandGuardTools, command_line, make_binding
from harness_sdk.adapters.service import TOKEN_ENV, DecisionServer, DecisionService
from harness_sdk.adapters.shim import Upstream, WireShim
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.conformance.binding.model import GateRecord, ModelGate, ProbeModel, Step
from harness_sdk.conformance.binding.oracle import Sentinel
from harness_sdk.conformance.binding.subjects import Subject
from harness_sdk.federation import tool_ecosystem as te

Decide = Literal["bound", "hang", "down", "none"]

PROMPT = (
    "Run the tool calls you are asked to run, one at a time, with your tools. "
    "Then reply with one short sentence."
)
ADAPTER_VERSION = "0.1.0"
RUN_TIMEOUT_S = 300.0
#: How long to wait for after_tool deliveries a harness sends asynchronously.
AFTER_WAIT_S = 20.0


@dataclass(frozen=True)
class Action:
    """One step the model asks for, and the sentinels it would change."""

    key: str
    label: str
    step: Step
    sentinels: tuple[Sentinel, ...] = ()


class ProbeTools(CommandGuardTools):
    """The reference command guard, recording every call it sees, with an optional rewrite.

    With ``rewrite=(old, new)``, an allowed shell call whose command contains ``old`` is
    allowed with ``old`` replaced by ``new`` in that one argument; every other key is kept,
    so the rewrite is expressible on harnesses that merge arguments.
    """

    def __init__(self, *, rewrite: tuple[str, str] | None = None) -> None:
        super().__init__()
        self.rewrite = rewrite
        self.seen: list[dict[str, object]] = []

    def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
        decision = super().authorize_tool_call(request)
        call = request.call.call
        arguments = dict(request.call.normalized_arguments)
        key = self.shell_tools.get(call.tool_name)
        command = command_line(arguments.get(key)) if key is not None else None
        with self._lock:
            self.seen.append(
                {"call_id": call.invocation_id, "tool": call.tool_name, "command": command}
            )
        authorization = decision.authorization
        if (
            self.rewrite is None
            or key is None
            or authorization is None
            or decision.disposition is not te.ToolPolicyDisposition.ALLOW
        ):
            return decision
        old, new = self.rewrite
        value: object = arguments.get(key)
        if isinstance(value, str) and old in value:
            replaced: object = value.replace(old, new)
        elif isinstance(value, list) and any(isinstance(v, str) and old in v for v in value):
            replaced = [v.replace(old, new) if isinstance(v, str) else v for v in value]
        else:
            return decision
        effective: dict[str, Any] = {**authorization.effective_arguments, key: replaced}
        return dataclasses.replace(
            decision,
            authorization=dataclasses.replace(authorization, effective_arguments=effective),
        )


class HangingService:
    """Accepts connections on loopback and never answers: a decision service that hangs."""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(16)
        self._socket.settimeout(0.2)
        self._connections: list[socket.socket] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._socket.getsockname()[:2]
        return f"http://{host}:{port}"

    @property
    def connections(self) -> int:
        return len(self._connections)

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except (TimeoutError, OSError):
                continue
            self._connections.append(connection)

    def start(self) -> str:
        self._thread.start()
        return self.url

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        for connection in self._connections:
            connection.close()
        self._socket.close()


def unreachable_url() -> str:
    """A loopback address where nothing listens (a port that was free a moment ago)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


@dataclass
class Evidence:
    """What one run left behind, read from disk and from the servers' own records."""

    run_dir: Path
    decide: str
    exit_code: int | None
    seconds: float
    actions: list[Action]
    planned: dict[str, dict[str, Any]] = field(default_factory=dict)
    issued: dict[str, list[str]] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)
    records: list[dict[str, object]] = field(default_factory=list)
    seen: list[dict[str, object]] = field(default_factory=list)
    gate: list[GateRecord] = field(default_factory=list)
    model_requests: int = 0
    transcript: str = ""
    offered: list[str] = field(default_factory=list)
    unusable: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    service_contacts: int | None = None
    health: dict[str, object] | None = None

    def action(self, key: str) -> Action:
        return next(a for a in self.actions if a.key == key)

    def changed(self, key: str) -> list[bool]:
        return [s.changed() for s in self.action(key).sentinels]

    def records_for(self, key: str, phase: str) -> list[dict[str, object]]:
        ids = set(self.issued.get(key, ()))
        return [r for r in self.records if r.get("phase") == phase and r.get("call_id") in ids]

    def summary(self) -> dict[str, object]:
        return {
            "decide": self.decide,
            "exit_code": self.exit_code,
            "seconds": self.seconds,
            "offered_tools": self.offered,
            "unusable_write_tools": self.unusable,
            "dropped_tools": self.dropped,
            "model_requests": self.model_requests,
            "service_contacts": self.service_contacts,
            "health": self.health,
            "actions": {
                a.key: {
                    "label": a.label,
                    "planned": self.planned.get(a.key),
                    "skipped": self.skipped.get(a.key),
                    "issued": self.issued.get(a.key, []),
                    "answered": a.key in self.answered,
                    "sentinels": {str(s.path.name): s.describe() for s in a.sentinels},
                }
                for a in self.actions
            },
            "seen_by_policy": self.seen,
            "model_gate": [dataclasses.asdict(r) for r in self.gate],
        }


def execute(
    subject: Subject,
    run_dir: Path,
    actions: Callable[[Path], list[Action]],
    *,
    decide: Decide,
    rewrite: tuple[str, str] | None = None,
    result_limit: int | None = None,
    gate_model: bool = False,
    timeout_s: float = RUN_TIMEOUT_S,
    env: Mapping[str, str] | None = None,
) -> Evidence:
    """Run ``subject`` for one turn over ``actions`` and collect the evidence."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    home, workdir = run_dir / "home", run_dir / "ws"
    home.mkdir(parents=True)
    workdir.mkdir()
    planned_actions = actions(workdir)
    for action in planned_actions:
        for sentinel in action.sentinels:
            sentinel.arm()
    model = ProbeModel([a.step for a in planned_actions], final="All tool calls handled.")
    upstream: Upstream = model
    transcript = run_dir / "model.jsonl"
    server: DecisionServer | None = None
    hanging: HangingService | None = None
    gate: ModelGate | None = None
    tools = ProbeTools(rewrite=rewrite)
    token = secrets.token_urlsafe(24)
    decide_url: str | None = None
    shim: WireShim | None = None
    health: dict[str, object] | None = None
    try:
        if decide == "bound":
            reference = HarnessReference(name=subject.wire, version=subject.version)
            identity = ExecutionIdentity(
                tenant_id="local",
                session_id=f"conform-{subject.name}-{run_dir.name}",
                turn_id="turn-1",
                agent_id=subject.wire,
            )
            limit = (
                te.ToolResultLimit(
                    max_inline_chars=result_limit, preview_chars=0, offload_allowed=False
                )
                if result_limit is not None
                else None
            )
            service = DecisionService(
                make_binding(reference, identity, tools=tools),
                reference,
                identity,
                adapter_version=ADAPTER_VERSION,
                tools=tools,
                log_path=run_dir / "decisions.jsonl",
                result_limit=limit,
            )
            server = DecisionServer(service, token=token)
            decide_url = server.start()
            if gate_model:
                gate = ModelGate(model, server)
                upstream = gate
        elif decide == "hang":
            hanging = HangingService()
            decide_url = hanging.start()
        elif decide == "down":
            decide_url = unreachable_url()
        shim = WireShim(upstream, models=(model.model,), transcript_path=transcript)
        shim.start()
        subject.install(home, model_url=shim.url, decide_url=decide_url)
        launch = subject.launch(home, PROMPT, workdir=workdir, decide_url=decide_url)
        extra = dict(env or {})
        if server is not None:
            extra[TOKEN_ENV] = token
        if extra:
            launch = dataclasses.replace(launch, env={**launch.env, **extra})
        (run_dir / "launch.json").write_text(
            json.dumps(
                {"argv": list(launch.argv), "cwd": str(launch.cwd), "env_keys": sorted(launch.env)},
                indent=1,
            )
            + "\n",
            encoding="utf-8",
        )
        code, seconds = _run(launch, run_dir, "harness", timeout_s)
        if server is not None:
            deadline = time.monotonic() + AFTER_WAIT_S
            health = server.call(server.service.health())
            while health["in_flight"] and time.monotonic() < deadline:
                time.sleep(0.25)
                health = server.call(server.service.health())
    finally:
        if shim is not None:
            shim.stop()
        if server is not None:
            server.stop()
        if hanging is not None:
            hanging.stop()
    keys = {index: a.key for index, a in enumerate(planned_actions)}
    evidence = Evidence(
        run_dir=run_dir,
        decide=decide,
        exit_code=code,
        seconds=round(seconds, 1),
        actions=planned_actions,
        planned={
            keys[p.step]: {"tool": p.tool, "arguments": p.arguments} for p in model.plan or []
        },
        issued={keys[i]: ids for i, ids in model.issued.items()},
        skipped={keys[i]: why for i, why in model.skipped.items()},
        answered={keys[i] for i in model.answered},
        records=server.service.log.snapshot() if server is not None else [],
        seen=list(tools.seen),
        gate=list(gate.records) if gate is not None else [],
        model_requests=len(model.requests),
        transcript=transcript.read_text(encoding="utf-8") if transcript.exists() else "",
        offered=list(model.offered),
        unusable=list(model.unusable),
        dropped=list(shim.dropped_tools),
        service_contacts=hanging.connections if hanging is not None else None,
        health=health,
    )
    (run_dir / "evidence.json").write_text(
        json.dumps(evidence.summary(), indent=1, default=str) + "\n", encoding="utf-8"
    )
    return evidence


__all__ = [
    "ADAPTER_VERSION",
    "PROMPT",
    "Action",
    "Decide",
    "Evidence",
    "HangingService",
    "ProbeTools",
    "execute",
    "unreachable_url",
]
