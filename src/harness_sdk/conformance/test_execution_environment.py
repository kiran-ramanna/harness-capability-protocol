# mypy: disable-error-code="attr-defined,misc,union-attr"
"""Reusable behavioral conformance for execution-environment providers."""

from __future__ import annotations

import asyncio
import inspect
import unittest
from dataclasses import FrozenInstanceError, is_dataclass, replace
from typing import Any

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import _ConformanceMixinBase
from harness_sdk.conformance.noncompliant_execution_environment import (
    InMemoryExecutionEnvironmentAdapter,
    NonCompliantExecutionEnvironmentAdapter,
)
from harness_sdk.substitution import execution_environment as ee

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "tenant-1"


def _identity(
    *,
    session_id: str | None = "session-1",
    agent_id: str | None = "agent-1",
    principal_id: str | None = "user-1",
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        agent_id=agent_id,
        principal_id=principal_id,
    )


_EXPECTED_EXPORTS = {
    "CAPABILITY_EXECUTION",
    "IsolationScope",
    "WorkspaceAccess",
    "ReusePolicy",
    "NetworkMode",
    "CommandTermination",
    "ReleaseDisposition",
    "ReleaseStatus",
    "EnvironmentScope",
    "RuntimeSelector",
    "WorkspacePolicy",
    "EnvironmentVariable",
    "EnvironmentPolicy",
    "EnvironmentVariableReport",
    "NetworkPolicy",
    "ResourceLimits",
    "EnvironmentRequest",
    "EnvironmentGuarantees",
    "EnvironmentLease",
    "CommandRequest",
    "CommandResult",
    "WorkspacePathRequest",
    "WorkspacePath",
    "FileWriteRequest",
    "FileWriteResult",
    "FileReadRequest",
    "FileReadResult",
    "ReleaseRequest",
    "ReleaseResult",
    "ExecutionEnvironmentError",
    "EnvironmentUnavailableError",
    "PolicyViolationError",
    "InactiveLeaseError",
    "WorkspaceViolationError",
    "FileTransferError",
    "CommandTransportError",
    "ExecutionEnvironmentProvider",
    "ExecutionWorkspaceFilesProvider",
}

#: The required core, and the one named extension it does not include.
_CORE_METHODS = (
    "acquire_environment",
    "execute_command",
    "release_environment",
)

_WORKSPACE_FILES_METHODS = (
    "resolve_workspace_path",
    "write_file",
    "read_file",
)

_EXPECTED_METHODS = _CORE_METHODS + _WORKSPACE_FILES_METHODS

_RECORD_TYPES = (
    ee.EnvironmentScope,
    ee.RuntimeSelector,
    ee.WorkspacePolicy,
    ee.EnvironmentVariable,
    ee.EnvironmentPolicy,
    ee.EnvironmentVariableReport,
    ee.NetworkPolicy,
    ee.ResourceLimits,
    ee.EnvironmentRequest,
    ee.EnvironmentGuarantees,
    ee.EnvironmentLease,
    ee.CommandRequest,
    ee.CommandResult,
    ee.WorkspacePathRequest,
    ee.WorkspacePath,
    ee.FileWriteRequest,
    ee.FileWriteResult,
    ee.FileReadRequest,
    ee.FileReadResult,
    ee.ReleaseRequest,
    ee.ReleaseResult,
)


def _sample_request(
    *,
    access: ee.WorkspaceAccess = ee.WorkspaceAccess.READ_WRITE,
    storage_bytes: int = 64,
) -> ee.EnvironmentRequest:
    host_root = None if access is ee.WorkspaceAccess.NONE else "/host/project"
    working_directory = None if access is ee.WorkspaceAccess.NONE else "."
    return ee.EnvironmentRequest(
        scope=ee.EnvironmentScope(
            identity=_identity(),
            isolation=ee.IsolationScope.SESSION,
        ),
        runtime=ee.RuntimeSelector(backend_id=None, image="example/runtime:immutable"),
        workspace=ee.WorkspacePolicy(
            access=access,
            host_root=host_root,
            working_directory=working_directory,
        ),
        environment=ee.EnvironmentPolicy(
            explicit_variables=(
                ee.EnvironmentVariable(name="EXPLICIT_TOKEN", value="intentional-value"),
            ),
            inherit_names=("LANG", "API_TOKEN", "MISSING_NAME"),
        ),
        network=ee.NetworkPolicy(mode=ee.NetworkMode.DENIED, profile=None),
        resources=ee.ResourceLimits(
            cpu_cores=1.0,
            memory_bytes=128 * 1024 * 1024,
            process_count=16,
            storage_bytes=storage_bytes,
        ),
        reuse=ee.ReusePolicy.REUSE,
        acquisition_timeout_ms=1_000,
    )


def _declared_methods(protocol: type) -> tuple[str, ...]:
    """Operations declared on ``protocol`` itself, ignoring anything inherited."""
    return tuple(
        sorted(
            name
            for name, member in vars(protocol).items()
            if not name.startswith("_") and inspect.isfunction(member)
        )
    )


def _operation(method_name: str):
    owner = (
        ee.ExecutionEnvironmentProvider
        if method_name in _CORE_METHODS
        else ee.ExecutionWorkspaceFilesProvider
    )
    return getattr(owner, method_name)


def _command(
    lease_id: str,
    command: str,
    *,
    max_output_bytes: int | None = 1024,
) -> ee.CommandRequest:
    return ee.CommandRequest(
        lease_id=lease_id,
        command=command,
        working_directory=".",
        timeout_ms=100,
        max_output_bytes=max_output_bytes,
    )


class ExecutionEnvironmentBindingSurfaceTests(unittest.TestCase):
    def test_model_driven_surface_is_published(self):
        missing = sorted(name for name in _EXPECTED_EXPORTS if not hasattr(ee, name))
        self.assertEqual(missing, [])

        # The surface is a core Protocol plus one extension Protocol, so the
        # operations are enumerated across both rather than on a single class.
        self.assertEqual(
            _declared_methods(ee.ExecutionEnvironmentProvider),
            tuple(sorted(_CORE_METHODS)),
        )
        self.assertEqual(
            _declared_methods(ee.ExecutionWorkspaceFilesProvider),
            tuple(sorted(_WORKSPACE_FILES_METHODS)),
        )

    def test_protocol_signatures_are_named_and_non_thin(self):
        for method_name in _EXPECTED_METHODS:
            signature = inspect.signature(_operation(method_name))
            self.assertNotEqual(signature.return_annotation, inspect.Signature.empty)
            for parameter in tuple(signature.parameters.values())[1:]:
                self.assertNotEqual(parameter.kind, inspect.Parameter.VAR_KEYWORD)
                self.assertNotEqual(parameter.annotation, inspect.Signature.empty)
            self.assertNotIn("Any", str(signature))
            self.assertNotIn("kwargs", str(signature))

    def test_published_records_are_frozen(self):
        for record_type in _RECORD_TYPES:
            self.assertTrue(is_dataclass(record_type), record_type.__name__)
            self.assertTrue(record_type.__dataclass_params__.frozen, record_type.__name__)

        # The absorbed names survive as read-only delegating properties, so nothing
        # can set a session id independently of the identity it belongs to.
        scope = _sample_request().scope
        self.assertEqual(scope.tenant_id, TENANT)
        self.assertEqual(scope.session_id, "session-1")
        self.assertEqual(scope.principal_id, "user-1")
        self.assertEqual(scope.agent_id, "agent-1")
        with self.assertRaises(FrozenInstanceError):
            scope.identity = _identity(session_id="other")
        # Read-only is asserted on the descriptor rather than by attempting a write: with
        # ``slots=True`` a frozen dataclass's ``__setattr__`` raises ``TypeError`` for any
        # non-field name, which would test a CPython quirk instead of the contract.
        self.assertIsNone(type(scope).session_id.fset)

    def test_file_read_request_names_its_memory_bound(self):
        fields = tuple(inspect.signature(ee.FileReadRequest).parameters)
        self.assertEqual(fields, ("lease_id", "path", "max_bytes"))


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness that only executes commands is a valid implementation.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is two class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. No file transfer."""

        def acquire_environment(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def execute_command(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def release_environment(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self):
        self.assertIsInstance(self._CoreOnly(), ee.ExecutionEnvironmentProvider)

    def test_core_only_does_not_satisfy_the_workspace_files_extension(self):
        """The load-bearing half. If the extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        self.assertNotIsInstance(self._CoreOnly(), ee.ExecutionWorkspaceFilesProvider)


class ExecutionEnvironmentConformance(_ConformanceMixinBase):
    """Plain mixin; executable subclasses supply one fresh provider per test."""

    def make_provider(self) -> Any:
        raise NotImplementedError

    def test_provider_is_runtime_protocol_and_factory_is_fresh(self):
        first = self.make_provider()
        second = self.make_provider()
        self.assertIsInstance(first, ee.ExecutionEnvironmentProvider)
        self.assertIsInstance(second, ee.ExecutionEnvironmentProvider)
        self.assertIsNot(first, second)

    def test_inherited_environment_is_sanitized(self):
        provider = self.make_provider()
        lease = asyncio.run(provider.acquire_environment(_sample_request()))

        self.assertEqual(
            lease.guarantees.variables.forwarded_names,
            ("EXPLICIT_TOKEN", "LANG"),
        )
        self.assertEqual(lease.guarantees.variables.blocked_names, ("API_TOKEN",))
        self.assertEqual(lease.guarantees.variables.missing_names, ("MISSING_NAME",))
        self.assertEqual(lease.guarantees.variables.warnings, ())
        self.assertNotIn("intentional-value", repr(lease))
        self.assertNotIn("must-not-cross", repr(lease))

    def test_invalid_policy_fails_before_reusable_runtime_exists(self):
        provider = self.make_provider()
        request = _sample_request()
        invalid = replace(
            request,
            network=ee.NetworkPolicy(mode=ee.NetworkMode.ISOLATED, profile=None),
        )

        async def exercise():
            with self.assertRaises(ee.PolicyViolationError):
                await provider.acquire_environment(invalid)

            return await provider.acquire_environment(request)

        lease = asyncio.run(exercise())
        self.assertFalse(lease.reused)

    def test_nonfinite_resource_limit_is_rejected(self):
        provider = self.make_provider()
        request = _sample_request()
        invalid = replace(
            request,
            resources=replace(request.resources, cpu_cores=float("nan")),
        )

        async def exercise():
            with self.assertRaises(ee.PolicyViolationError):
                await provider.acquire_environment(invalid)

        asyncio.run(exercise())

    def test_retained_runtime_reuses_identity_with_a_new_lease(self):
        provider = self.make_provider()
        request = _sample_request()

        async def exercise():
            first = await provider.acquire_environment(request)
            await provider.write_file(
                ee.FileWriteRequest(
                    lease_id=first.lease_id,
                    path="state/value.bin",
                    content=b"durable",
                )
            )
            released = await provider.release_environment(
                ee.ReleaseRequest(
                    lease_id=first.lease_id,
                    disposition=ee.ReleaseDisposition.RETAIN,
                )
            )

            second = await provider.acquire_environment(request)
            restored = await provider.read_file(
                ee.FileReadRequest(
                    lease_id=second.lease_id,
                    path="state/value.bin",
                    max_bytes=None,
                )
            )
            return first, second, released, restored

        first, second, released, restored = asyncio.run(exercise())
        self.assertEqual(released.status, ee.ReleaseStatus.RETAINED)
        self.assertTrue(second.reused)
        self.assertEqual(second.runtime_id, first.runtime_id)
        self.assertNotEqual(second.lease_id, first.lease_id)
        self.assertEqual(restored.content, b"durable")

    def test_command_stop_reasons_and_output_bound_are_distinct(self):
        provider = self.make_provider()

        async def exercise():
            lease = await provider.acquire_environment(_sample_request())
            failed = await provider.execute_command(_command(lease.lease_id, "exit 7"))
            timed_out = await provider.execute_command(_command(lease.lease_id, "timeout"))
            cancelled = await provider.execute_command(_command(lease.lease_id, "cancel"))
            limited = await provider.execute_command(
                _command(lease.lease_id, "resource-limit")
            )
            truncated = await provider.execute_command(
                _command(lease.lease_id, "emit abcdef", max_output_bytes=3)
            )
            return failed, timed_out, cancelled, limited, truncated

        failed, timed_out, cancelled, limited, truncated = asyncio.run(exercise())

        self.assertEqual(
            (failed.termination, failed.exit_code),
            (ee.CommandTermination.EXITED, 7),
        )
        self.assertEqual(
            (timed_out.termination, timed_out.exit_code),
            (ee.CommandTermination.TIMED_OUT, None),
        )
        self.assertEqual(cancelled.termination, ee.CommandTermination.CANCELLED)
        self.assertEqual(limited.termination, ee.CommandTermination.RESOURCE_LIMIT)
        self.assertEqual(truncated.stdout, "abc")
        self.assertTrue(truncated.output_truncated)

    def test_workspace_bytes_are_confined_and_storage_bounded(self):
        provider = self.make_provider()

        async def exercise():
            lease = await provider.acquire_environment(_sample_request(storage_bytes=8))

            written = await provider.write_file(
                ee.FileWriteRequest(
                    lease_id=lease.lease_id,
                    path="nested/data.bin",
                    content=b"12345678",
                )
            )
            read = await provider.read_file(
                ee.FileReadRequest(
                    lease_id=lease.lease_id,
                    path="nested/data.bin",
                    max_bytes=8,
                )
            )
            return lease, written, read

        lease, written, read = asyncio.run(exercise())

        self.assertEqual(written.bytes_written, 8)
        self.assertEqual(written.path.relative_path, "nested/data.bin")
        self.assertTrue(written.path.runtime_path.endswith("/nested/data.bin"))
        self.assertEqual(read.content, b"12345678")

        with self.assertRaises(ee.WorkspaceViolationError):
            provider.resolve_workspace_path(
                ee.WorkspacePathRequest(lease_id=lease.lease_id, path="../escape")
            )

        async def rejected_write():
            with self.assertRaises(ee.FileTransferError):
                await provider.write_file(
                    ee.FileWriteRequest(
                        lease_id=lease.lease_id,
                        path="other.bin",
                        content=b"x",
                    )
                )

        asyncio.run(rejected_write())

        async def rejected_read():
            with self.assertRaises(ee.FileTransferError):
                await provider.read_file(
                    ee.FileReadRequest(
                        lease_id=lease.lease_id,
                        path="nested/data.bin",
                        max_bytes=4,
                    )
                )

        asyncio.run(rejected_read())

    def test_read_only_workspace_rejects_writes(self):
        provider = self.make_provider()

        async def exercise():
            lease = await provider.acquire_environment(
                _sample_request(access=ee.WorkspaceAccess.READ_ONLY)
            )
            with self.assertRaises(ee.WorkspaceViolationError):
                await provider.write_file(
                    ee.FileWriteRequest(
                        lease_id=lease.lease_id,
                        path="forbidden.bin",
                        content=b"x",
                    )
                )

        asyncio.run(exercise())

    def test_recycle_is_idempotent_clears_state_and_invalidates_old_lease(self):
        provider = self.make_provider()
        request = _sample_request()

        async def exercise():
            first = await provider.acquire_environment(request)
            await provider.write_file(
                ee.FileWriteRequest(
                    lease_id=first.lease_id,
                    path="state.bin",
                    content=b"dirty",
                )
            )

            released = await provider.release_environment(
                ee.ReleaseRequest(
                    lease_id=first.lease_id,
                    disposition=ee.ReleaseDisposition.RECYCLE,
                )
            )
            repeated = await provider.release_environment(
                ee.ReleaseRequest(
                    lease_id=first.lease_id,
                    disposition=ee.ReleaseDisposition.DESTROY,
                )
            )
            with self.assertRaises(ee.InactiveLeaseError):
                await provider.execute_command(_command(first.lease_id, "echo old"))

            second = await provider.acquire_environment(request)
            with self.assertRaises(ee.FileTransferError):
                await provider.read_file(
                    ee.FileReadRequest(
                        lease_id=second.lease_id,
                        path="state.bin",
                        max_bytes=None,
                    )
                )
            return first, second, released, repeated

        first, second, released, repeated = asyncio.run(exercise())

        self.assertEqual(released.status, ee.ReleaseStatus.RECYCLED)
        self.assertEqual(repeated.status, ee.ReleaseStatus.ALREADY_RELEASED)
        self.assertTrue(second.reused)
        self.assertEqual(second.runtime_id, first.runtime_id)

    def test_destroy_requires_a_new_runtime(self):
        provider = self.make_provider()
        request = _sample_request()

        async def exercise():
            first = await provider.acquire_environment(request)
            destroyed = await provider.release_environment(
                ee.ReleaseRequest(
                    lease_id=first.lease_id,
                    disposition=ee.ReleaseDisposition.DESTROY,
                )
            )
            second = await provider.acquire_environment(request)
            return first, second, destroyed

        first, second, destroyed = asyncio.run(exercise())

        self.assertEqual(destroyed.status, ee.ReleaseStatus.DESTROYED)
        self.assertFalse(second.reused)
        self.assertNotEqual(second.runtime_id, first.runtime_id)


class ExecutionEnvironmentContractTests(
    ExecutionEnvironmentConformance,
    unittest.TestCase,
):
    def make_provider(self):
        return InMemoryExecutionEnvironmentAdapter(
            host_environment={
                "LANG": "C.UTF-8",
                "API_TOKEN": "must-not-cross",
                "HOME": "/workspace/test",
            }
        )


class ExecutionEnvironmentFixtureDiscriminationTests(unittest.TestCase):
    def test_fixture_rejects_structural_adapter_that_forwards_credentials(self):
        class KnownBadCase(ExecutionEnvironmentConformance, unittest.TestCase):
            def make_provider(self):
                return NonCompliantExecutionEnvironmentAdapter(
                    host_environment={
                        "LANG": "C.UTF-8",
                        "API_TOKEN": "must-not-cross",
                    }
                )

        case = KnownBadCase("test_inherited_environment_is_sanitized")
        result = unittest.TestResult()
        case.run(result)

        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertIn("API_TOKEN", result.failures[0][1])


if __name__ == "__main__":
    unittest.main()
