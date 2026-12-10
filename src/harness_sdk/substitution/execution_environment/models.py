"""Data models for the execution-environment capability.

See the package docstring (``harness_sdk.substitution.execution_environment``)
for the normative contract. This module holds the capability constant, closed
classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.common.identity import ExecutionIdentity

CAPABILITY_EXECUTION = "execution"


class IsolationScope(StrEnum):
    """Runtime/workspace sharing key, always bounded by tenant."""

    SESSION = "session"
    AGENT = "agent"
    SHARED = "shared"


class WorkspaceAccess(StrEnum):
    """Maximum host workspace projection granted to the environment."""

    NONE = "none"
    READ_ONLY = "read_only"
    READ_WRITE = "read_write"


class ReusePolicy(StrEnum):
    """Whether acquisition requires a new runtime or permits compatible reuse."""

    FRESH = "fresh"
    REUSE = "reuse"


class NetworkMode(StrEnum):
    """Network reachability guarantee."""

    DENIED = "denied"
    ISOLATED = "isolated"
    UNRESTRICTED = "unrestricted"


class CommandTermination(StrEnum):
    """Typed reason a started command stopped."""

    EXITED = "exited"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    RESOURCE_LIMIT = "resource_limit"


class ReleaseDisposition(StrEnum):
    """Requested treatment of runtime and workspace state."""

    RETAIN = "retain"
    RECYCLE = "recycle"
    DESTROY = "destroy"


class ReleaseStatus(StrEnum):
    """Observed release outcome."""

    RETAINED = "retained"
    RECYCLED = "recycled"
    DESTROYED = "destroyed"
    ALREADY_RELEASED = "already_released"


@dataclass(frozen=True, slots=True)
class EnvironmentScope:
    """Embedded identity plus this dimension's runtime/workspace sharing key.

    Identity is embedded rather than restated. ``tenant_id``, ``principal_id``,
    ``session_id`` and ``agent_id`` remain readable as properties, so every existing reader
    keeps working and only construction sites moved. They are read-only by design: nothing
    can set a session id on a scope independently of the identity it belongs to, which is
    the invariant the change exists to establish.

    ``isolation`` stays here — it is this dimension's own concept, naming which runtime and
    workspace two acquisitions may share, and no other dimension has it.

    Properties coexist with ``slots=True`` because they are class attributes rather than
    instance fields.
    """

    identity: ExecutionIdentity
    isolation: IsolationScope

    def __post_init__(self) -> None:
        # tenant, principal, session and agent were all required `str` before identity was
        # embedded; `tenant_id` stays required by `ExecutionIdentity` itself, and the
        # other three are restored here. An execution environment is always acquired for a
        # known principal, in a known session, on behalf of a known agent — the isolation
        # key depends on it.
        if not self.identity.principal_id:
            raise ValueError("EnvironmentScope.identity must name a principal")
        if not self.identity.session_id:
            raise ValueError("EnvironmentScope.identity must name a session")
        if not self.identity.agent_id:
            raise ValueError("EnvironmentScope.identity must name an agent")

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id

    @property
    def principal_id(self) -> str | None:
        return self.identity.principal_id

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id


@dataclass(frozen=True, slots=True)
class RuntimeSelector:
    """Optional provider backend and image/profile constraint."""

    backend_id: str | None
    image: str | None


@dataclass(frozen=True, slots=True)
class WorkspacePolicy:
    """Host workspace projection and initial relative working directory."""

    access: WorkspaceAccess
    host_root: str | None
    working_directory: str | None


@dataclass(frozen=True, slots=True)
class EnvironmentVariable:
    """One explicit environment value intentionally supplied by the host."""

    name: str
    value: str


@dataclass(frozen=True, slots=True)
class EnvironmentPolicy:
    """Explicit values plus an allowlist of provider-host names to inherit."""

    explicit_variables: tuple[EnvironmentVariable, ...]
    inherit_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EnvironmentVariableReport:
    """Sanitization result that reports names but never environment values."""

    forwarded_names: tuple[str, ...]
    blocked_names: tuple[str, ...]
    missing_names: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NetworkPolicy:
    """Network mode and optional provider-managed isolated profile."""

    mode: NetworkMode
    profile: str | None


@dataclass(frozen=True, slots=True)
class ResourceLimits:
    """Optional enforceable CPU, memory, process, and storage ceilings."""

    cpu_cores: float | None
    memory_bytes: int | None
    process_count: int | None
    storage_bytes: int | None


@dataclass(frozen=True, slots=True)
class EnvironmentRequest:
    """Complete atomic request for an execution environment."""

    scope: EnvironmentScope
    runtime: RuntimeSelector
    workspace: WorkspacePolicy
    environment: EnvironmentPolicy
    network: NetworkPolicy
    resources: ResourceLimits
    reuse: ReusePolicy
    acquisition_timeout_ms: int | None


@dataclass(frozen=True, slots=True)
class EnvironmentGuarantees:
    """Effective access, network, resources, and environment projection."""

    workspace_access: WorkspaceAccess
    network: NetworkPolicy
    resources: ResourceLimits
    variables: EnvironmentVariableReport


@dataclass(frozen=True, slots=True)
class EnvironmentLease:
    """Provider-issued logical use right with effective guarantees."""

    lease_id: str
    runtime_id: str
    backend_id: str
    scope: EnvironmentScope
    workspace_root: str | None
    working_directory: str | None
    guarantees: EnvironmentGuarantees
    reused: bool


@dataclass(frozen=True, slots=True)
class CommandRequest:
    """Command intent bound to one active environment lease."""

    lease_id: str
    command: str
    working_directory: str | None
    timeout_ms: int | None
    max_output_bytes: int | None


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Normalized command streams, elapsed time, and typed termination."""

    termination: CommandTermination
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float
    output_truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspacePathRequest:
    """Lease-bound request to normalize a logical workspace path."""

    lease_id: str
    path: str


@dataclass(frozen=True, slots=True)
class WorkspacePath:
    """Canonical relative path and its runtime-visible representation."""

    relative_path: str
    runtime_path: str


@dataclass(frozen=True, slots=True)
class FileWriteRequest:
    """Immutable bytes to replace at a logical workspace path."""

    lease_id: str
    path: str
    content: bytes


@dataclass(frozen=True, slots=True)
class FileWriteResult:
    """Resolved path and committed byte count."""

    path: WorkspacePath
    bytes_written: int


@dataclass(frozen=True, slots=True)
class FileReadRequest:
    """Lease-bound request for bytes with an optional positive allocation bound."""

    lease_id: str
    path: str
    max_bytes: int | None


@dataclass(frozen=True, slots=True)
class FileReadResult:
    """Resolved path and a fresh immutable byte payload."""

    path: WorkspacePath
    content: bytes


@dataclass(frozen=True, slots=True)
class ReleaseRequest:
    """Lease and requested runtime/workspace disposition."""

    lease_id: str
    disposition: ReleaseDisposition


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    """Idempotent release outcome for one known lease."""

    lease_id: str
    status: ReleaseStatus


class ExecutionEnvironmentError(RuntimeError):
    """Base error for execution-environment contract failures."""


class EnvironmentUnavailableError(ExecutionEnvironmentError):
    """No compatible capacity/backend was available before the deadline."""


class PolicyViolationError(ExecutionEnvironmentError):
    """The requested policy is malformed, unsafe, unsupported, or unenforceable."""


class InactiveLeaseError(ExecutionEnvironmentError):
    """The lease is unknown, released, expired, or no longer backed by a runtime."""


class WorkspaceViolationError(ExecutionEnvironmentError):
    """Workspace access or path confinement was violated."""


class FileTransferError(ExecutionEnvironmentError):
    """Authorized in-workspace file transfer failed."""


class CommandTransportError(ExecutionEnvironmentError):
    """A command could not be dispatched or returned no trustworthy result."""
