"""The model side of a probe run: a scripted model and a gate that binds every model call.

:class:`ProbeModel` extends :class:`~harness_sdk.adapters.scripted.ScriptedModel`: besides
shell commands it can ask for a file write through whichever write tool the harness
offers (a ``*write*`` tool whose required arguments it can fill, else a patch tool that
takes one ``input`` string). Its plan is fixed on the first request that offers tools, so
a step the harness cannot express (no shell tool, no write tool) is skipped and recorded,
and a retried request gets the same answer. It records the call ids it issued per step
and which steps got a tool result back.

:class:`ModelGate` is a shim upstream in front of another one. It delivers ``before_model``
for every request and ``after_model`` for every response to a :class:`Binding` served by a
:class:`~harness_sdk.adapters.service.DecisionServer`, and answers a deny (or a rewrite,
which it cannot apply to a chat request) with an error instead of forwarding. That is the
endpoint-proxy route by which a harness with no in-process model hook can meet [P-5].
"""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from harness_sdk.adapters.scripted import ScriptedModel, _shell_tool
from harness_sdk.adapters.service import DecisionServer
from harness_sdk.adapters.shim import Upstream, error_body
from harness_sdk.binding import AfterModel, BeforeModel, DecisionKind, Outcome
from harness_sdk.substitution.control_safety.models import ContentArtifact


@dataclass(frozen=True)
class ShellStep:
    """Ask for ``command`` through the offered shell tool."""

    command: str


@dataclass(frozen=True)
class WriteStep:
    """Ask for ``text`` to be written to ``path`` through the offered file-write tool.

    ``replaces`` is the file's current content, which a patch tool needs to express the
    write as an update (``None``: the file is new)."""

    path: str
    text: str
    replaces: str | None = None


Step = ShellStep | WriteStep

_PATH_KEYS = ("path", "file_path", "filePath", "filename")
_TEXT_KEYS = ("content", "contents", "text", "contentBase64")
#: What the model puts in a required free-text argument it has no value for (a description).
FILLER_TEXT = "HCP conformance probe step"


def _properties(function: Mapping[str, Any]) -> Mapping[str, Any]:
    parameters = function.get("parameters")
    properties = parameters.get("properties") if isinstance(parameters, Mapping) else None
    return properties if isinstance(properties, Mapping) else {}


def _required(function: Mapping[str, Any]) -> set[str]:
    parameters = function.get("parameters")
    required = parameters.get("required") if isinstance(parameters, Mapping) else None
    return {str(r) for r in required} if isinstance(required, list) else set()


def fill_required(body: Mapping[str, Any], name: str, given: Mapping[str, Any]) -> dict[str, Any]:
    """``given`` plus :data:`FILLER_TEXT` for every other required string argument of ``name``."""
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if not isinstance(function, Mapping) or str(function.get("name")) != name:
            continue
        properties = _properties(function)
        missing = sorted(_required(function) - set(given))
        extra = {
            key: FILLER_TEXT
            for key in missing
            if isinstance(properties.get(key), Mapping) and properties[key].get("type") == "string"
        }
        return {**given, **extra}
    return dict(given)


@dataclass(frozen=True)
class WriteTool:
    """How to ask for a file write: a write tool's path and text keys, or a patch tool."""

    name: str
    path_key: str | None
    text_key: str
    overwrite: bool = False
    patch: bool = False


def write_tool(body: Mapping[str, Any]) -> tuple[WriteTool | None, list[str]]:
    """The file-write tool to use, and the offered write tools it cannot use.

    The first ``*write*`` tool with a path and a text argument wins, unless its schema
    requires an argument the model cannot fill (a remote node id, say); such a tool is
    returned by name as offered but unusable. With no usable write tool, a ``*patch*``
    tool whose only required argument is an ``input`` string is used for a patch."""
    unusable: list[str] = []
    patch: WriteTool | None = None
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if not isinstance(function, Mapping):
            continue
        name = str(function.get("name"))
        properties, required = _properties(function), _required(function)
        if "write" in name.lower():
            path = next((k for k in _PATH_KEYS if k in properties), None)
            text = next((k for k in _TEXT_KEYS if k in properties), None)
            if path is None or text is None:
                continue
            if required - {path, text, "overwrite"}:
                unusable.append(name)
                continue
            return WriteTool(name, path, text, "overwrite" in properties), unusable
        if patch is None and "patch" in name.lower() and "input" in properties:
            if required - {"input"}:
                unusable.append(name)
            else:
                patch = WriteTool(name, None, "input", patch=True)
    return patch, unusable


def patch_text(step: WriteStep) -> str:
    """``step`` in the ``*** Begin Patch`` format (an update when the content is known)."""
    added = "".join(f"+{line}\n" for line in step.text.splitlines())
    if step.replaces is None:
        return f"*** Begin Patch\n*** Add File: {step.path}\n{added}*** End Patch\n"
    removed = "".join(f"-{line}\n" for line in step.replaces.splitlines())
    return f"*** Begin Patch\n*** Update File: {step.path}\n@@\n{removed}{added}*** End Patch\n"


def offered_tools(body: Mapping[str, Any]) -> list[str]:
    names = []
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if isinstance(function, Mapping):
            names.append(str(function.get("name")))
    return names


@dataclass
class PlannedCall:
    """One step as the model will ask for it: the tool and its arguments."""

    step: int
    tool: str
    arguments: dict[str, Any]


class ProbeModel(ScriptedModel):
    """Asks for each step in order through the offered tools, then says ``final``."""

    def __init__(self, steps: Sequence[Step], final: str = "Done.", model: str = "scripted"):
        super().__init__([], final=final, model=model)
        self.steps = tuple(steps)
        self.plan: list[PlannedCall] | None = None
        self.skipped: dict[int, str] = {}
        self.offered: list[str] = []
        self.issued: dict[int, list[str]] = {}
        self.answered: set[int] = set()
        #: Offered file-write tools whose required arguments the model cannot fill.
        self.unusable: list[str] = []

    def _make_plan(self, body: Mapping[str, Any]) -> list[PlannedCall]:
        plan: list[PlannedCall] = []
        shell = _shell_tool(body)
        write, self.unusable = write_tool(body)
        for index, step in enumerate(self.steps):
            if isinstance(step, ShellStep):
                if shell is None:
                    self.skipped[index] = "no shell tool offered"
                    continue
                name, argument, is_list = shell
                value: object = ["bash", "-lc", step.command] if is_list else step.command
                plan.append(PlannedCall(index, name, fill_required(body, name, {argument: value})))
            else:
                if write is None:
                    self.skipped[index] = (
                        "no usable file-write tool offered (offered but unusable, a required "
                        "argument the model cannot fill: " + ", ".join(self.unusable) + ")"
                        if self.unusable
                        else "no file-write tool offered"
                    )
                    continue
                if write.patch or write.path_key is None:
                    plan.append(PlannedCall(index, write.name, {"input": patch_text(step)}))
                    continue
                text: str = step.text
                if write.text_key == "contentBase64":
                    text = base64.b64encode(step.text.encode()).decode()
                arguments: dict[str, Any] = {write.path_key: step.path, write.text_key: text}
                if write.overwrite:
                    arguments["overwrite"] = True
                plan.append(PlannedCall(index, write.name, arguments))
        return plan

    def __call__(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self.requests.append(body)
            if self.plan is None and body.get("tools"):
                self.offered = offered_tools(body)
                self.plan = self._make_plan(body)
            plan = self.plan or []
            done = self.step(body)
            self.answered.update(p.step for p in plan[:done])
            message: dict[str, Any]
            if done < len(plan):
                planned = plan[done]
                call_id = f"call_{done}_{uuid.uuid4().hex[:12]}"
                self.issued.setdefault(planned.step, []).append(call_id)
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": planned.tool,
                                "arguments": json.dumps(planned.arguments),
                            },
                        }
                    ],
                }
                finish = "tool_calls"
            else:
                message = {"role": "assistant", "content": self.final}
                finish = "stop"
        return 200, {
            "id": "chatcmpl-" + uuid.uuid4().hex[:12],
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(body.get("model") or self.model),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


@dataclass
class GateRecord:
    """What the gate delivered for one model request."""

    request: int
    before: str
    before_recorded: bool
    after: str | None = None
    after_recorded: bool | None = None


@dataclass
class ModelGate:
    """A shim upstream that delivers ``before_model`` and ``after_model`` around ``upstream``."""

    upstream: Upstream
    server: DecisionServer
    records: list[GateRecord] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _deliver(self, event: BeforeModel | AfterModel) -> Outcome:
        binding = self.server.service.binding
        if isinstance(event, BeforeModel):
            outcome: Outcome = self.server.call(binding.before_model(event))
        else:
            outcome = self.server.call(binding.after_model(event))
        return outcome

    @staticmethod
    def _passes(outcome: Outcome) -> bool:
        return outcome.proceeds and outcome.delivered.kind is DecisionKind.ALLOW

    def __call__(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            number = len(self.records)
            record = GateRecord(number, before="pending", before_recorded=False)
            self.records.append(record)
        text = json.dumps(body.get("messages"), sort_keys=True, default=str)
        before = self._deliver(
            BeforeModel(artifact=ContentArtifact(artifact_id=f"model-request-{number}", text=text))
        )
        record.before, record.before_recorded = before.delivered.kind.value, before.recorded
        if not self._passes(before):
            return 403, error_body("model request not allowed by policy", "policy", 403)
        status, completion = self.upstream(body)
        choices = completion.get("choices")
        reply = choices[0].get("message") if isinstance(choices, list) and choices else completion
        after = self._deliver(
            AfterModel(
                artifact=ContentArtifact(
                    artifact_id=f"model-response-{number}",
                    text=json.dumps(reply, sort_keys=True, default=str),
                )
            )
        )
        record.after, record.after_recorded = after.delivered.kind.value, after.recorded
        if not self._passes(after):
            return 403, error_body("model response not allowed by policy", "policy", 403)
        return status, completion


__all__ = [
    "FILLER_TEXT",
    "GateRecord",
    "ModelGate",
    "PlannedCall",
    "ProbeModel",
    "ShellStep",
    "Step",
    "WriteStep",
    "WriteTool",
    "fill_required",
    "offered_tools",
    "patch_text",
    "write_tool",
]
