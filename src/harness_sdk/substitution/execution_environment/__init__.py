"""Execution environment capability for policy-bound runtimes.

The provider owns environment acquisition, command execution, release,
workspace path resolution, and bounded file transfer. This seam is substituted
inside the agent loop because policy, identity, workspace state, and resource
limits are live turn inputs. Backend process, container, or pod handles remain
behind a provider-issued ``EnvironmentLease``.

Workspace, environment, network, and resource requirements form one atomic
``EnvironmentRequest`` rather than independent post-acquisition mutators.

The normative contract is language-neutral. Frozen dataclasses, tuples,
``StrEnum``, exceptions, and ``Protocol`` are the Python 3.13 binding.

Every operation except ``resolve_workspace_path`` is ``async def`` (Class B, see
``CHANGELOG.md``): acquisition, execution, release, and file transfer are all I/O against
a real backend runtime, and an async harness has no sync spelling to offer them without a
thread bridge. Path resolution stays sync — it is pure computation against an already-open
lease, in both the Python reference adapter and the TypeScript harness the change was
argued against.
"""

from __future__ import annotations

from harness_sdk.substitution.execution_environment.models import (
    CAPABILITY_EXECUTION,
    CommandRequest,
    CommandResult,
    CommandTermination,
    CommandTransportError,
    EnvironmentGuarantees,
    EnvironmentLease,
    EnvironmentPolicy,
    EnvironmentRequest,
    EnvironmentScope,
    EnvironmentUnavailableError,
    EnvironmentVariable,
    EnvironmentVariableReport,
    ExecutionEnvironmentError,
    FileReadRequest,
    FileReadResult,
    FileTransferError,
    FileWriteRequest,
    FileWriteResult,
    InactiveLeaseError,
    IsolationScope,
    NetworkMode,
    NetworkPolicy,
    PolicyViolationError,
    ReleaseDisposition,
    ReleaseRequest,
    ReleaseResult,
    ReleaseStatus,
    ResourceLimits,
    ReusePolicy,
    RuntimeSelector,
    WorkspaceAccess,
    WorkspacePath,
    WorkspacePathRequest,
    WorkspacePolicy,
    WorkspaceViolationError,
)
from harness_sdk.substitution.execution_environment.protocol import (
    ExecutionEnvironmentProvider,
    ExecutionWorkspaceFilesProvider,
)

__all__ = [
    "CAPABILITY_EXECUTION",
    "CommandRequest",
    "CommandResult",
    "CommandTermination",
    "CommandTransportError",
    "EnvironmentGuarantees",
    "EnvironmentLease",
    "EnvironmentPolicy",
    "EnvironmentRequest",
    "EnvironmentScope",
    "EnvironmentUnavailableError",
    "EnvironmentVariable",
    "EnvironmentVariableReport",
    "ExecutionEnvironmentError",
    "ExecutionEnvironmentProvider",
    "ExecutionWorkspaceFilesProvider",
    "FileReadRequest",
    "FileReadResult",
    "FileTransferError",
    "FileWriteRequest",
    "FileWriteResult",
    "InactiveLeaseError",
    "IsolationScope",
    "NetworkMode",
    "NetworkPolicy",
    "PolicyViolationError",
    "ReleaseDisposition",
    "ReleaseRequest",
    "ReleaseResult",
    "ReleaseStatus",
    "ResourceLimits",
    "ReusePolicy",
    "RuntimeSelector",
    "WorkspaceAccess",
    "WorkspacePath",
    "WorkspacePathRequest",
    "WorkspacePolicy",
    "WorkspaceViolationError",
]
