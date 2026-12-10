# mypy: disable-error-code="return-value"
"""In-memory execution adapters, including one deliberate policy violation.

The filename stays outside unittest's default ``test*.py`` discovery pattern.
Running it directly executes the real conformance fixture against the adapter
that forwards credential-shaped inherited environment variables.
"""

from __future__ import annotations

import math
import re
import unittest
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from harness_sdk.substitution import execution_environment as ee

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_NAME = re.compile(r"(?:API_KEY|TOKEN|PASSWORD|PRIVATE_KEY|SECRET)$", re.IGNORECASE)


@dataclass
class _Runtime:
    runtime_id: str
    request: ee.EnvironmentRequest
    environment: dict[str, str]
    files: dict[str, bytes] = field(default_factory=dict)
    active_lease_id: str | None = None
    destroyed: bool = False


@dataclass
class _LeaseState:
    runtime: _Runtime
    active: bool = True


class InMemoryExecutionEnvironmentAdapter:
    """Behavioral fake used by the reusable conformance fixture."""

    def __init__(self, host_environment: dict[str, str] | None = None) -> None:
        self._host_environment = dict(host_environment or {})
        self._runtimes_by_scope: dict[tuple[str, ...], _Runtime] = {}
        self._leases: dict[str, _LeaseState] = {}
        self._runtime_serial = 0
        self._lease_serial = 0

    @staticmethod
    def _normalize_path(path: str) -> str:
        if not path or path.startswith("/"):
            raise ee.WorkspaceViolationError("workspace paths must be non-empty and relative")
        candidate = PurePosixPath(path)
        if any(part in ("", "..") for part in candidate.parts):
            raise ee.WorkspaceViolationError("workspace path escapes its root")
        normalized = candidate.as_posix()
        if normalized in ("", "."):
            raise ee.WorkspaceViolationError("workspace path must name an entry")
        return normalized

    @classmethod
    def _normalize_working_directory(cls, path: str) -> str:
        if path == ".":
            return path
        return cls._normalize_path(path)

    @staticmethod
    def _positive_optional(value: int | float | None, name: str) -> None:
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ee.PolicyViolationError(f"{name} must be positive")

    def _validate_request(self, request: ee.EnvironmentRequest) -> None:
        scope = request.scope
        if not scope.tenant_id or not scope.principal_id or not scope.session_id:
            raise ee.PolicyViolationError("scope identifiers must be non-empty")
        if scope.agent_id is not None and not scope.agent_id:
            raise ee.PolicyViolationError("agent_id must be non-empty when present")
        if scope.isolation is ee.IsolationScope.AGENT and not scope.agent_id:
            raise ee.PolicyViolationError("agent isolation requires agent_id")

        if request.runtime.backend_id is not None and not request.runtime.backend_id:
            raise ee.PolicyViolationError("backend_id must be non-empty when present")
        if request.runtime.image is not None and not request.runtime.image:
            raise ee.PolicyViolationError("image must be non-empty when present")

        workspace = request.workspace
        if workspace.access is ee.WorkspaceAccess.NONE:
            if workspace.host_root is not None or workspace.working_directory is not None:
                raise ee.PolicyViolationError(
                    "workspace-disabled environments cannot project paths"
                )
        else:
            if workspace.host_root is not None and not workspace.host_root.startswith("/"):
                raise ee.PolicyViolationError("host_root must be absolute")
            if workspace.working_directory is None:
                raise ee.PolicyViolationError("workspace access requires a working directory")
            self._normalize_working_directory(workspace.working_directory)

        explicit_names: set[str] = set()
        for variable in request.environment.explicit_variables:
            if not _ENV_NAME.fullmatch(variable.name):
                raise ee.PolicyViolationError(f"invalid environment name: {variable.name!r}")
            if variable.name in explicit_names:
                raise ee.PolicyViolationError(
                    f"duplicate explicit environment name: {variable.name}"
                )
            if "\0" in variable.value:
                raise ee.PolicyViolationError(f"environment value contains NUL: {variable.name}")
            explicit_names.add(variable.name)

        inherited_names: set[str] = set()
        for name in request.environment.inherit_names:
            if not _ENV_NAME.fullmatch(name):
                raise ee.PolicyViolationError(f"invalid inherited environment name: {name!r}")
            if name in inherited_names:
                raise ee.PolicyViolationError(f"duplicate inherited environment name: {name}")
            inherited_names.add(name)

        network = request.network
        if network.mode is ee.NetworkMode.ISOLATED:
            if not network.profile:
                raise ee.PolicyViolationError("isolated network mode requires a profile")
        elif network.profile is not None:
            raise ee.PolicyViolationError("only isolated network mode accepts a profile")

        limits = request.resources
        self._positive_optional(limits.cpu_cores, "cpu_cores")
        self._positive_optional(limits.memory_bytes, "memory_bytes")
        self._positive_optional(limits.process_count, "process_count")
        self._positive_optional(limits.storage_bytes, "storage_bytes")
        self._positive_optional(request.acquisition_timeout_ms, "acquisition_timeout_ms")

    @staticmethod
    def _is_blocked_inherited(name: str) -> bool:
        return _SECRET_NAME.search(name) is not None

    def _project_environment(
        self,
        policy: ee.EnvironmentPolicy,
    ) -> tuple[dict[str, str], ee.EnvironmentVariableReport]:
        projected = {variable.name: variable.value for variable in policy.explicit_variables}
        forwarded = list(projected)
        blocked: list[str] = []
        missing: list[str] = []
        warnings: list[str] = []

        for name in policy.inherit_names:
            if name in projected:
                continue
            if self._is_blocked_inherited(name):
                blocked.append(name)
                continue
            value = self._host_environment.get(name)
            if value is None:
                missing.append(name)
                continue
            if "\0" in value:
                blocked.append(name)
                continue
            if len(value) > 32768:
                warnings.append(f"{name}: value exceeds 32768 characters")
            projected[name] = value
            forwarded.append(name)

        report = ee.EnvironmentVariableReport(
            forwarded_names=tuple(forwarded),
            blocked_names=tuple(blocked),
            missing_names=tuple(missing),
            warnings=tuple(warnings),
        )
        return projected, report

    @staticmethod
    def _scope_key(scope: ee.EnvironmentScope) -> tuple[str, ...]:
        if scope.isolation is ee.IsolationScope.SESSION:
            return ("session", scope.tenant_id, scope.principal_id, scope.session_id)
        if scope.isolation is ee.IsolationScope.AGENT:
            return ("agent", scope.tenant_id, scope.principal_id, scope.agent_id or "")
        return ("shared", scope.tenant_id)

    @staticmethod
    def _compatible(left: ee.EnvironmentRequest, right: ee.EnvironmentRequest) -> bool:
        return bool(
            left.scope == right.scope
            and left.runtime == right.runtime
            and left.workspace == right.workspace
            and left.environment == right.environment
            and left.network == right.network
            and left.resources == right.resources
        )

    async def acquire_environment(self, request: ee.EnvironmentRequest) -> ee.EnvironmentLease:
        self._validate_request(request)
        projected, report = self._project_environment(request.environment)
        scope_key = self._scope_key(request.scope)
        runtime = self._runtimes_by_scope.get(scope_key)
        reused = False

        if request.reuse is ee.ReusePolicy.REUSE and runtime is not None and not runtime.destroyed:
            if runtime.active_lease_id is not None:
                raise ee.EnvironmentUnavailableError(
                    "compatible runtime already has an active lease"
                )
            if not self._compatible(runtime.request, request):
                raise ee.PolicyViolationError("retained runtime has incompatible guarantees")
            reused = True
            runtime.environment = projected
        else:
            self._runtime_serial += 1
            runtime = _Runtime(
                runtime_id=f"runtime-{self._runtime_serial}",
                request=request,
                environment=projected,
            )
            self._runtimes_by_scope[scope_key] = runtime

        self._lease_serial += 1
        lease_id = f"lease-{self._lease_serial}"
        runtime.active_lease_id = lease_id
        self._leases[lease_id] = _LeaseState(runtime=runtime)

        root = None
        working_directory = None
        if request.workspace.access is not ee.WorkspaceAccess.NONE:
            root = f"/runtime/{runtime.runtime_id}/workspace"
            relative_cwd = request.workspace.working_directory or "."
            working_directory = root if relative_cwd == "." else f"{root}/{relative_cwd}"

        backend_id = request.runtime.backend_id or "memory"
        return ee.EnvironmentLease(
            lease_id=lease_id,
            runtime_id=runtime.runtime_id,
            backend_id=backend_id,
            scope=request.scope,
            workspace_root=root,
            working_directory=working_directory,
            guarantees=ee.EnvironmentGuarantees(
                workspace_access=request.workspace.access,
                network=request.network,
                resources=request.resources,
                variables=report,
            ),
            reused=reused,
        )

    def _active_runtime(self, lease_id: str) -> _Runtime:
        state = self._leases.get(lease_id)
        if state is None or not state.active or state.runtime.destroyed:
            raise ee.InactiveLeaseError(f"inactive lease: {lease_id}")
        return state.runtime

    async def execute_command(self, request: ee.CommandRequest) -> ee.CommandResult:
        runtime = self._active_runtime(request.lease_id)
        if not request.command:
            raise ee.PolicyViolationError("command must be non-empty")
        self._positive_optional(request.timeout_ms, "timeout_ms")
        self._positive_optional(request.max_output_bytes, "max_output_bytes")
        if request.working_directory is not None:
            if runtime.request.workspace.access is ee.WorkspaceAccess.NONE:
                raise ee.WorkspaceViolationError("environment has no workspace")
            self._normalize_working_directory(request.working_directory)

        if request.command == "exit 7":
            termination = ee.CommandTermination.EXITED
            exit_code = 7
            stdout, stderr = "", "command failed"
        elif request.command == "timeout":
            termination = ee.CommandTermination.TIMED_OUT
            exit_code = None
            stdout, stderr = "", "command timed out"
        elif request.command == "cancel":
            termination = ee.CommandTermination.CANCELLED
            exit_code = None
            stdout, stderr = "", "command cancelled"
        elif request.command == "resource-limit":
            termination = ee.CommandTermination.RESOURCE_LIMIT
            exit_code = None
            stdout, stderr = "", "resource limit reached"
        elif request.command == "show-env":
            termination = ee.CommandTermination.EXITED
            exit_code = 0
            stdout = "\n".join(
                f"{name}={value}" for name, value in sorted(runtime.environment.items())
            )
            stderr = ""
        elif request.command.startswith("emit "):
            termination = ee.CommandTermination.EXITED
            exit_code = 0
            stdout, stderr = request.command[5:], ""
        else:
            termination = ee.CommandTermination.EXITED
            exit_code = 0
            stdout, stderr = f"ran:{request.command}", ""

        truncated = False
        if request.max_output_bytes is not None:
            remaining = request.max_output_bytes
            stdout_bytes = stdout.encode()
            stderr_bytes = stderr.encode()
            if len(stdout_bytes) + len(stderr_bytes) > remaining:
                truncated = True
                kept_stdout = stdout_bytes[:remaining]
                remaining -= len(kept_stdout)
                kept_stderr = stderr_bytes[:remaining]
                stdout = kept_stdout.decode(errors="ignore")
                stderr = kept_stderr.decode(errors="ignore")

        return ee.CommandResult(
            termination=termination,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=1.0,
            output_truncated=truncated,
        )

    def resolve_workspace_path(self, request: ee.WorkspacePathRequest) -> ee.WorkspacePath:
        runtime = self._active_runtime(request.lease_id)
        if runtime.request.workspace.access is ee.WorkspaceAccess.NONE:
            raise ee.WorkspaceViolationError("environment has no workspace")
        relative = self._normalize_path(request.path)
        return ee.WorkspacePath(
            relative_path=relative,
            runtime_path=f"/runtime/{runtime.runtime_id}/workspace/{relative}",
        )

    async def write_file(self, request: ee.FileWriteRequest) -> ee.FileWriteResult:
        runtime = self._active_runtime(request.lease_id)
        if runtime.request.workspace.access is not ee.WorkspaceAccess.READ_WRITE:
            raise ee.WorkspaceViolationError("workspace is not writable")
        path = self.resolve_workspace_path(
            ee.WorkspacePathRequest(lease_id=request.lease_id, path=request.path)
        )
        content = bytes(request.content)
        old_size = len(runtime.files.get(path.relative_path, b""))
        new_total = sum(len(value) for value in runtime.files.values()) - old_size + len(content)
        storage_limit = runtime.request.resources.storage_bytes
        if storage_limit is not None and new_total > storage_limit:
            raise ee.FileTransferError("workspace storage limit exceeded")
        runtime.files[path.relative_path] = content
        return ee.FileWriteResult(path=path, bytes_written=len(content))

    async def read_file(self, request: ee.FileReadRequest) -> ee.FileReadResult:
        runtime = self._active_runtime(request.lease_id)
        if runtime.request.workspace.access is ee.WorkspaceAccess.NONE:
            raise ee.WorkspaceViolationError("environment has no workspace")
        self._positive_optional(request.max_bytes, "max_bytes")
        path = self.resolve_workspace_path(
            ee.WorkspacePathRequest(lease_id=request.lease_id, path=request.path)
        )
        try:
            content = runtime.files[path.relative_path]
        except KeyError as exc:
            raise ee.FileTransferError(f"file not found: {path.relative_path}") from exc
        if request.max_bytes is not None and len(content) > request.max_bytes:
            raise ee.FileTransferError("file exceeds requested read bound")
        return ee.FileReadResult(path=path, content=bytes(content))

    async def release_environment(self, request: ee.ReleaseRequest) -> ee.ReleaseResult:
        state = self._leases.get(request.lease_id)
        if state is None:
            raise ee.InactiveLeaseError(f"unknown lease: {request.lease_id}")
        if not state.active:
            return ee.ReleaseResult(
                lease_id=request.lease_id,
                status=ee.ReleaseStatus.ALREADY_RELEASED,
            )

        runtime = state.runtime
        state.active = False
        runtime.active_lease_id = None
        if request.disposition is ee.ReleaseDisposition.RETAIN:
            status = ee.ReleaseStatus.RETAINED
        elif request.disposition is ee.ReleaseDisposition.RECYCLE:
            runtime.files.clear()
            runtime.environment.clear()
            status = ee.ReleaseStatus.RECYCLED
        else:
            runtime.files.clear()
            runtime.environment.clear()
            runtime.destroyed = True
            scope_key = self._scope_key(runtime.request.scope)
            if self._runtimes_by_scope.get(scope_key) is runtime:
                self._runtimes_by_scope.pop(scope_key)
            status = ee.ReleaseStatus.DESTROYED

        return ee.ReleaseResult(lease_id=request.lease_id, status=status)


class NonCompliantExecutionEnvironmentAdapter(InMemoryExecutionEnvironmentAdapter):
    """Structurally complete adapter that forwards inherited credentials."""

    @staticmethod
    def _is_blocked_inherited(name: str) -> bool:
        return False


if __name__ == "__main__":
    from harness_sdk.conformance.test_execution_environment import (
        ExecutionEnvironmentConformance,
    )

    class NonCompliantExecutionEnvironmentConformance(
        ExecutionEnvironmentConformance,
        unittest.TestCase,
    ):
        def make_provider(self):
            return NonCompliantExecutionEnvironmentAdapter(
                host_environment={
                    "LANG": "C.UTF-8",
                    "API_TOKEN": "must-not-cross",
                }
            )

    unittest.main()
