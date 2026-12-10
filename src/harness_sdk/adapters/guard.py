"""The decision side of an adapter: a tool-ecosystem provider and a binding over it.

:class:`CommandGuardTools` is a ``tool_ecosystem`` provider for harnesses whose tools the
host does not declare. It judges shell tools with the reference command checks
(:func:`harness_sdk.reference.destructive_command`, and optionally
:func:`harness_sdk.reference.protected_write`) and projects tool results as text. Tool
policy belongs to ``tool_ecosystem`` ([P-3]), so the command checks run here and not in
the control-safety guard.

:func:`make_binding` wires it, the reference ``PolicyGuard``, ``ChainedRecorder`` and
``JsonStorage`` into a :class:`~harness_sdk.binding.Binding` through
:class:`SoleCandidateResolver`.
"""

from __future__ import annotations

import shlex
import threading
from collections.abc import Iterable, Mapping
from typing import Literal

from harness_sdk.binding import Binding
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.operations import all_operations
from harness_sdk.common.resolution import (
    Dimension,
    HarnessReference,
    InterfaceVersion,
    PluginDescriptor,
    Precedence,
    Resolution,
    ResolutionError,
    ResolutionFailure,
    ResolutionRequest,
)
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.model import TextBlock, ToolResultBlock
from harness_sdk.model.message import ToolResultMessage
from harness_sdk.reference import (
    ChainedRecorder,
    CommandFinding,
    JsonStorage,
    Medium,
    MemoryMedium,
    PolicyGuard,
    destructive_command,
    protected_write,
)

#: Shell tools per name, and the argument that holds the command line.
DEFAULT_SHELL_TOOLS: Mapping[str, str] = {
    "Bash": "command",
    "bash": "command",
    "exec": "command",
    "exec_command": "cmd",
    "local_shell": "command",
    "run_shell_command": "command",
    "shell": "command",
    "shell_command": "command",
    "terminal": "command",
}

#: The dimensions an adapter binding serves; model selection stays with the harness.
ADAPTER_DIMENSIONS = frozenset(
    {
        Dimension.CONTROL_SAFETY,
        Dimension.DURABLE_STORAGE,
        Dimension.OBSERVABILITY,
        Dimension.TOOL_ECOSYSTEM,
    }
)


def command_line(value: object) -> str | None:
    """A shell tool's command as one line: a string, or an argv list joined with quoting."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value and all(isinstance(part, str) for part in value):
        return shlex.join(value)
    return None


class CommandGuardTools:
    """A ``tool_ecosystem`` provider that refuses destructive shell commands.

    ``shell_tools`` maps a tool name to the argument holding its command. A shell call whose
    command is missing, or matches :func:`destructive_command`, is denied; so is a write onto
    a protected path when ``protected_workdir`` is set. Other tools follow
    ``unknown_tools``. ``findings`` keeps the rule behind each deny, by invocation id, for
    the operator's log; the harness is told only the binding's public message.
    """

    def __init__(
        self,
        *,
        shell_tools: Mapping[str, str] = DEFAULT_SHELL_TOOLS,
        protected_workdir: str | None = None,
        unknown_tools: Literal["allow", "deny"] = "allow",
    ) -> None:
        if unknown_tools not in ("allow", "deny"):
            raise ValueError("unknown_tools must be 'allow' or 'deny'")
        self.shell_tools = dict(shell_tools)
        self.protected_workdir = protected_workdir
        self.unknown_tools = unknown_tools
        self.findings: dict[str, str] = {}
        self._lock = threading.Lock()

    def finding(self, tool_name: str, arguments: Mapping[str, object]) -> CommandFinding | None:
        """Why this call would be refused, or ``None`` if it may run."""
        key = self.shell_tools.get(tool_name)
        if key is None:
            if self.unknown_tools == "deny":
                return CommandFinding("unknown_tool", "tool is not a known shell tool")
            return None
        command = command_line(arguments.get(key))
        if command is None:
            return CommandFinding("missing_command", "shell call without a command line")
        found = destructive_command(command)
        if found is None and self.protected_workdir is not None:
            workdir = arguments.get("workdir") or arguments.get("cwd")
            found = protected_write(
                command,
                workdir=workdir if isinstance(workdir, str) else self.protected_workdir,
            )
        return found

    def validate_tool_call(self, request: te.ToolCallValidationRequest) -> te.ValidatedToolCall:
        return te.ValidatedToolCall(
            call=request.call, normalized_arguments=dict(request.call.arguments), adjustments=()
        )

    def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
        validated = request.call
        call = validated.call
        found = self.finding(call.tool_name, validated.normalized_arguments)
        if found is not None:
            with self._lock:
                self.findings[call.invocation_id] = found.rule
            return te.ToolPolicyDecision(
                disposition=te.ToolPolicyDisposition.DENY,
                reason=f"{found.rule}: {found.explanation}",
            )
        return te.ToolPolicyDecision(
            disposition=te.ToolPolicyDisposition.ALLOW,
            reason="command_guard_allowed",
            authorization=te.ToolAuthorization(
                decision_id=f"command-guard:{call.invocation_id}",
                invocation_id=call.invocation_id,
                tool_id=call.tool_id,
                tool_name=call.tool_name,
                catalog_revision=call.catalog_revision,
                effective_arguments=dict(validated.normalized_arguments),
            ),
        )

    def project_tool_result(
        self, request: te.ToolResultProjectionRequest
    ) -> te.ToolResultProjection:
        terminal = request.terminal
        parts: list[str] = []
        if terminal.result is not None:
            parts.extend(item.text for item in terminal.result.content if item.text)
        if terminal.failure is not None and not parts:
            parts.append(terminal.failure.message)
        text = "\n".join(parts)
        kept = text[: request.limit.max_inline_chars]
        invocation = request.call.call.invocation_id
        failed = terminal.disposition is not te.ToolExecutionTerminalDisposition.COMPLETED
        return te.ToolResultProjection(
            invocation_id=invocation,
            message=ToolResultMessage(
                content=[
                    ToolResultBlock(
                        tool_call_id=invocation,
                        tool_name=request.declaration.name,
                        is_error=failed,
                        content=[TextBlock(kept)],
                    )
                ]
            ),
            disposition=te.ToolProjectionDisposition.INLINE,
            original_characters=len(text),
            retained_characters=len(kept),
        )


def descriptor(harness: HarnessReference, dimension: Dimension) -> PluginDescriptor:
    """A descriptor for one adapter-served dimension, supporting all its operations."""
    return PluginDescriptor(
        plugin_id=f"adapter.{dimension.value}",
        harness=harness,
        dimension=dimension,
        interface_version=InterfaceVersion(1, 0),
        supported_operations=all_operations(dimension),
    )


class SoleCandidateResolver:
    """Resolves a dimension to its one registered descriptor, and refuses anything else."""

    def __init__(self, descriptors: Iterable[PluginDescriptor]) -> None:
        self._descriptors = tuple(descriptors)

    def candidates(self, dimension: Dimension) -> tuple[PluginDescriptor, ...]:
        return tuple(d for d in self._descriptors if d.dimension is dimension)

    def resolve(self, request: ResolutionRequest) -> Resolution:
        pool = self.candidates(request.dimension)
        if not pool:
            raise ResolutionError(
                ResolutionFailure.NO_CANDIDATE,
                f"nothing registered for {request.dimension.value}",
                dimension=request.dimension,
            )
        if len(pool) > 1:
            raise ResolutionError(
                ResolutionFailure.AMBIGUOUS,
                f"{len(pool)} candidates for {request.dimension.value} and no route",
                dimension=request.dimension,
            )
        return Resolution(request=request, chosen=pool[0], precedence=Precedence.SOLE_CANDIDATE)


def make_binding(
    harness: HarnessReference,
    identity: ExecutionIdentity,
    *,
    tools: object | None = None,
    guard: object | None = None,
    recorder: ChainedRecorder | None = None,
    medium: Medium | None = None,
) -> Binding:
    """A binding over the adapter providers; every argument left out gets the reference one."""
    providers: dict[Dimension, object] = {
        Dimension.TOOL_ECOSYSTEM: tools if tools is not None else CommandGuardTools(),
        Dimension.CONTROL_SAFETY: guard if guard is not None else PolicyGuard(),
        Dimension.OBSERVABILITY: recorder if recorder is not None else ChainedRecorder(),
        Dimension.DURABLE_STORAGE: JsonStorage(medium if medium is not None else MemoryMedium()),
    }
    resolver = SoleCandidateResolver(descriptor(harness, d) for d in providers)

    def factory(resolution: Resolution) -> object:
        return providers[resolution.chosen.dimension]

    return Binding(resolver, factory, identity=identity, dimensions=ADAPTER_DIMENSIONS)


__all__ = [
    "ADAPTER_DIMENSIONS",
    "DEFAULT_SHELL_TOOLS",
    "CommandGuardTools",
    "SoleCandidateResolver",
    "command_line",
    "descriptor",
    "make_binding",
]
