"""Protocol surface for the execution-environment capability.

See the package docstring (``harness_sdk.substitution.execution_environment``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.execution_environment.models import (
    CommandRequest,
    CommandResult,
    EnvironmentLease,
    EnvironmentRequest,
    FileReadRequest,
    FileReadResult,
    FileWriteRequest,
    FileWriteResult,
    ReleaseRequest,
    ReleaseResult,
    WorkspacePath,
    WorkspacePathRequest,
)


@runtime_checkable
class ExecutionEnvironmentProvider(Protocol):
    """Core execution contract: place, run, and release under policy.

    Acquire, execute, release is the minimum to run a command under policy — an
    implementation missing any one of the three cannot run anything a caller could use.
    File transfer is a separate capability, declared as the ``workspace_files`` extension
    below: a harness that only executes commands is viable, because a command can
    carry its own inputs and report its own outputs.
    """

    async def acquire_environment(self, request: EnvironmentRequest) -> EnvironmentLease:
        """Validate all policy, allocate/reuse a runtime, and return guarantees.

        Failure is atomic: no partially configured runtime may become visible or
        reusable. Requested limits are enforced or rejected, never silently
        weakened.

        Backend construction alone is insufficient. The provider validates
        host policy before allocation and reports the effective guarantees
        that the acquired runtime enforces.
        """
        ...

    async def execute_command(self, request: CommandRequest) -> CommandResult:
        """Execute inside the active lease and preserve the typed stop reason.

        A non-zero process exit is a result. Timeout, cancellation, and resource
        termination remain distinct. Dispatch/result-integrity failure raises
        ``CommandTransportError``.

        Backend-specific outcomes are normalized into typed termination values
        without collapsing timeout, cancellation, resource termination, or
        process exit.
        """
        ...

    async def release_environment(self, request: ReleaseRequest) -> ReleaseResult:
        """Invalidate the lease and retain, cleanly recycle, or destroy state.

        Repeating release for a known lease returns ``already_released``. Failed
        recycle cleanup must quarantine/destroy state rather than expose a dirty
        runtime.

        Release owns backend shutdown, workspace cleanup, pool return, and
        quarantine as one lifecycle obligation.
        """
        ...


@runtime_checkable
class ExecutionWorkspaceFilesProvider(ExecutionEnvironmentProvider, Protocol):
    """Extension ``workspace_files``: move bytes in and out of the workspace.

    Acquire, execute and release is the minimum to run a command under policy; file
    transfer is a separate capability, and a harness that only executes is viable. A
    command may carry its inputs in its own text and report its outputs on its own
    streams, so a provider without this extension is still usable — which is why path
    resolution and byte transfer are declared here rather than in the core.
    """

    def resolve_workspace_path(self, request: WorkspacePathRequest) -> WorkspacePath:
        """Return a normalized runtime path without permitting workspace escape.

        Path translation is rooted in the leased workspace and rejects
        traversal before any backend I/O.
        """
        ...

    async def write_file(self, request: FileWriteRequest) -> FileWriteResult:
        """Replace one in-workspace regular file and report committed bytes.

        Read-only/disabled projections, path escape, unsafe targets, and storage
        overflow fail rather than reporting a partial write.

        The provider reports committed bytes and the resolved runtime path only
        after replacement succeeds.
        """
        ...

    async def read_file(self, request: FileReadRequest) -> FileReadResult:
        """Read a fresh byte payload from one authorized workspace path.

        Missing files and backend I/O failures raise ``FileTransferError`` rather
        than becoming empty content.

        The provider enforces the requested byte bound and returns raw content
        without converting backend failures into an empty payload.
        """
        ...
