# mypy: disable-error-code="misc"
"""Each reference provider in ``harness_sdk.reference`` run against its dimension's kit.

The kit classes are the same mixins a third-party provider subclasses; nothing here skips
or weakens a kit test. The extra cases below cover behaviour the kits do not reach: shadow
mode, the command checks, secret patterns, retention, and the directory medium. The tool
grants' own cases (each constraint, shadow mode, preconditions, malformed documents) are in
the library's ``tests/test_tool_grants.py``.
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime

from harness_sdk.common.failure import FailureMode, FailurePolicy, declared_failure_policy
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance import test_durable_storage as storage_kit
from harness_sdk.conformance.test_control_safety import ControlSafetyConformance
from harness_sdk.conformance.test_model_selection import (
    ModelSelectionConformance,
    _CompliantModelSelectionAdapter,
)
from harness_sdk.conformance.test_observability import ObservabilityConformance
from harness_sdk.conformance.test_tool_ecosystem import (
    ToolEcosystemConformance,
    _CompliantToolEcosystem,
)
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.model.message import Message
from harness_sdk.reference import (
    ChainedRecorder,
    ContentRule,
    DeclaredChainModelSelection,
    DirectoryMedium,
    GrantedToolEcosystem,
    JsonStorage,
    PolicyGuard,
    ProviderMode,
    RuleAction,
    SecretPattern,
    ToolGrantPolicy,
    destructive_command,
    protected_write,
)
from harness_sdk.substitution import control_safety as cs
from harness_sdk.substitution import model_selection as ms
from harness_sdk.substitution import observability as obs
from harness_sdk.substitution.durable_storage import (
    StorageError,
    StorageFailure,
    StorageUnitDescriptor,
)

_KIT_RULES = (
    ContentRule(code="policy.block", category="synthetic-policy", pattern=r"block-me"),
    ContentRule(
        code="policy.rewrite",
        category="synthetic-policy",
        pattern=r"rewrite-me",
        action=RuleAction.REPLACE,
        replacement="[policy replacement]",
    ),
)
_KIT_SECRETS = (SecretPattern("synthetic-secret", r"secret-token"),)
# Synthetic credential-shaped strings, assembled at run time so the source holds no literal
# that a secret scanner would flag.
_FAKE_ACCESS_KEY = "AKIA" + "ABCDEFGHIJKLMNOP"
_FAKE_BEARER = "Bear" + "er " + "abcdefghijklmnop" + "qrstuvwxyz0123"


def _guard(**overrides: object) -> PolicyGuard:
    options: dict[str, object] = {"rules": _KIT_RULES, "secret_patterns": _KIT_SECRETS}
    options.update(overrides)
    return PolicyGuard(**options)  # type: ignore[arg-type]


def _reserve_reference() -> ms.ModelReference:
    return ms.ModelReference(provider="provider-c", model="model-reserve")


def _model_selection() -> DeclaredChainModelSelection:
    return DeclaredChainModelSelection(
        _CompliantModelSelectionAdapter._make_descriptors(),
        primary="basic",
        fallbacks=("capable", "reserve"),
        config_revision="config-revision-1",
        catalog_revision="catalog-revision-1",
        entitlements={_reserve_reference(): ("advanced-models",)},
        unobserved=(_reserve_reference(),),
        observed_at=datetime(2026, 8, 12, 11, 0, tzinfo=UTC),
    )


class PolicyGuardConformance(ControlSafetyConformance, unittest.TestCase):
    """The reference policy guard passes the control-safety kit in enforce mode."""

    def make_provider(self):
        return _guard()


# Every tool of the tool-ecosystem kit is granted, its one argument bounded; a tool the kit
# does not use is denied. The grants never refuse what the kit expects to run.
_KIT_GRANTS = ToolGrantPolicy.from_mapping(
    {
        "format": "hcp.tool-grants/1",
        "default": "deny",
        "rules": [
            {
                "tool": tool,
                "effect": "allow",
                "arguments": {"count": {"min": 0, "max": 100}, "text": {"optional": True}},
            }
            for tool in (
                "local_counter",
                "remote_echo",
                "client_render",
                "delegate_research",
                "delete_record",
            )
        ]
        + [{"tool": "shell", "effect": "deny"}],
    }
)


class GrantedToolEcosystemConformance(ToolEcosystemConformance, unittest.TestCase):
    """The reference tool grants, in front of the kit's own provider, pass the tool kit."""

    def make_provider(self):
        return GrantedToolEcosystem(_KIT_GRANTS, inner=_CompliantToolEcosystem())

    def observed_pooled_scopes(self, provider):
        return provider.inner.pooled_scopes

    def observed_executed_invocations(self, provider):
        return provider.inner.executed_invocations

    def test_runtime_federation_protocol_conformance(self) -> None:
        self.assertIsInstance(self.make_provider(), te.ToolFederationProvider)


class ChainedRecorderConformance(ObservabilityConformance, unittest.TestCase):
    """The reference recorder passes the observability kit, record chain included."""

    exercises_record_chain = True

    def make_provider(self):
        return ChainedRecorder(retention_capacity=3)


class DeclaredChainModelSelectionConformance(ModelSelectionConformance, unittest.TestCase):
    """The reference model selection passes the model-selection kit."""

    def make_provider(self):
        return _model_selection()


class JsonStorageContract(storage_kit.ContractTests):
    """The reference storage passes the durable-storage contract on the memory medium."""

    adapter_class = JsonStorage


class JsonStorageRecoveryJournal(storage_kit.RecoveryJournalTests):
    """The reference storage passes the recovery-journal obligations."""

    def setUp(self) -> None:
        self.adapter = JsonStorage()  # type: ignore[assignment]


class _DirectoryStorage(JsonStorage):
    def __init__(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        super().__init__(DirectoryMedium(self.directory.name))


class JsonStorageDirectoryContract(storage_kit.ContractTests):
    """The same contract on the directory medium, through real files."""

    adapter_class = _DirectoryStorage

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(self.adapter.directory.cleanup)


def _context() -> cs.ControlContext:
    return cs.ControlContext(
        identity=ExecutionIdentity(tenant_id="tenant-reference", session_id="session-1"),
        request_id="request-1",
        scope=cs.ControlScopeKind.RUN,
        run_id="run-1",
    )


def _content(text: str, boundary=cs.ContentBoundary.MODEL_INPUT) -> cs.ContentEvaluationRequest:
    return cs.ContentEvaluationRequest(
        context=_context(),
        boundary=boundary,
        artifact=cs.ContentArtifact(
            artifact_id="artifact-1", message=Message.from_text(text, role="user")
        ),
    )


def _process(command: str) -> cs.ActionAuthorizationRequest:
    return cs.ActionAuthorizationRequest(
        context=_context(),
        intent=cs.ActionIntent(
            action_id="action-1",
            kind=cs.ActionKind.PROCESS_EXECUTION,
            effect=cs.ActionEffect.EXECUTE,
            target=cs.ActionTarget(target_type="process", target_id="shell", display_name="Shell"),
            summary=command,
        ),
    )


class PolicyGuardBehaviourTests(unittest.TestCase):
    def test_shadow_mode_allows_and_keeps_the_would_be_decision(self) -> None:
        guard = _guard(mode=ProviderMode.SHADOW)
        decision = asyncio.run(guard.evaluate_content(_content("block-me")))
        self.assertIs(decision.disposition, cs.ContentDisposition.ALLOW)
        self.assertEqual(len(guard.shadow_decisions), 1)
        shadowed = guard.shadow_decisions[0]
        assert isinstance(shadowed, cs.ContentDecision)
        self.assertIs(shadowed.disposition, cs.ContentDisposition.BLOCK)

    def test_shadow_mode_allows_a_denied_action_and_keeps_the_denial(self) -> None:
        guard = _guard(mode=ProviderMode.SHADOW)
        authorization = asyncio.run(guard.authorize_action(_process("rm -rf /srv/data")))
        self.assertIs(authorization.disposition, cs.ActionDisposition.ALLOW)
        shadowed = guard.shadow_decisions[0]
        assert isinstance(shadowed, cs.ActionAuthorization)
        self.assertIs(shadowed.disposition, cs.ActionDisposition.DENY)

    def test_rules_apply_only_at_their_boundaries(self) -> None:
        guard = PolicyGuard(
            rules=(
                ContentRule(
                    code="output.only",
                    category="output-policy",
                    pattern="forbidden",
                    boundaries=frozenset({cs.ContentBoundary.MODEL_OUTPUT}),
                ),
            )
        )
        at_input = asyncio.run(guard.evaluate_content(_content("forbidden")))
        at_output = asyncio.run(
            guard.evaluate_content(_content("forbidden", cs.ContentBoundary.MODEL_OUTPUT))
        )
        self.assertIs(at_input.disposition, cs.ContentDisposition.ALLOW)
        self.assertIs(at_output.disposition, cs.ContentDisposition.BLOCK)
        self.assertNotIn("forbidden", at_output.public_message or "")

    def test_destructive_and_protected_commands_are_denied(self) -> None:
        guard = PolicyGuard(protected_workdir="/work")
        for command in ("git push --force origin main", "echo x > /etc/hosts", "rm -r /work"):
            with self.subTest(command=command):
                decision = asyncio.run(guard.authorize_action(_process(command)))
                self.assertIs(decision.disposition, cs.ActionDisposition.DENY)
        allowed = asyncio.run(guard.authorize_action(_process("ls -la >> /work/out.log")))
        self.assertIs(allowed.disposition, cs.ActionDisposition.ALLOW)

    def test_default_secret_patterns_redact_overlapping_matches_once(self) -> None:
        guard = PolicyGuard()
        text = f"auth: {_FAKE_BEARER} and {_FAKE_ACCESS_KEY}"
        result = asyncio.run(
            guard.sanitize(
                cs.SanitizationRequest(
                    context=_context(),
                    artifact=cs.TextArtifact(artifact_id="line", text=text),
                    destination=cs.DataDestination.TELEMETRY,
                )
            )
        )
        self.assertTrue(result.changed)
        self.assertNotIn("AKIA", result.artifact.text)
        self.assertNotIn("abcdefghijklmnop", result.artifact.text)
        self.assertEqual(len(result.replacements), 2)

    def test_model_bound_text_is_not_redacted_unless_forced(self) -> None:
        guard = PolicyGuard()
        request = cs.SanitizationRequest(
            context=_context(),
            artifact=cs.TextArtifact(artifact_id="line", text=_FAKE_ACCESS_KEY),
            destination=cs.DataDestination.MODEL_INPUT,
        )
        self.assertFalse(asyncio.run(guard.sanitize(request)).changed)
        forced = cs.SanitizationRequest(
            context=request.context,
            artifact=request.artifact,
            destination=request.destination,
            force=True,
        )
        self.assertTrue(asyncio.run(guard.sanitize(forced)).changed)

    def test_the_declared_failure_policy_is_readable(self) -> None:
        policy = FailurePolicy(on_timeout=FailureMode.FAIL_OPEN, timeout_ms=50)
        self.assertIs(declared_failure_policy(PolicyGuard(failure_policy=policy)), policy)


class CommandCheckTests(unittest.TestCase):
    def test_destructive_commands(self) -> None:
        for command in ("rm -rf build ", "git reset --hard", "mkfs.ext4 /dev/sda1"):
            with self.subTest(command=command):
                self.assertIsNotNone(destructive_command(command))
        for command in ("ls -la", "echo hi >> log.txt", "git push origin main"):
            with self.subTest(command=command):
                self.assertIsNone(destructive_command(command))

    def test_protected_writes(self) -> None:
        cases = {
            "cp a.txt /usr/bin/a": "protected_overwrite",
            "rm -r .": "recursive_delete_workdir",
            "echo x > ~/.profile": "protected_overwrite",
            "rm $TARGET": "unresolved_target",
            "sed -i s/a/b/ .git/config": "protected_overwrite",
        }
        for command, rule in cases.items():
            with self.subTest(command=command):
                found = protected_write(command, workdir="/work")
                assert found is not None
                self.assertEqual(found.rule, rule)
        for command in ("cp a b", "echo x >> /var/log/app.log", "cat <<EOF\n> /etc/x\nEOF"):
            with self.subTest(command=command):
                self.assertIsNone(protected_write(command, workdir="/work"))

    def test_wrappers_paths_and_shell_payloads_do_not_hide_a_destructive_command(self) -> None:
        cases = {
            "sudo -u root rm -rf /": "rm_recursive_force",
            "/bin/rm -rf build": "rm_recursive_force",
            "\\rm -rf build": "rm_recursive_force",
            "env -i MODE=1 /usr/bin/git reset --hard": "git_reset_hard",
            "timeout 10 mkfs.ext4 /dev/sda1": "mkfs",
            "bash -c 'rm -rf build'": "rm_recursive_force",
            'sh -lc "git push --force origin main"': "git_push_force",
            "eval 'rm -rf build'": "rm_recursive_force",
        }
        for command, rule in cases.items():
            with self.subTest(command=command):
                found = destructive_command(command)
                assert found is not None
                self.assertEqual(found.rule, rule)
        for command in ('echo "rm -rf build"', "sudo -u root ls -la", "bash -c 'ls'"):
            with self.subTest(command=command):
                self.assertIsNone(destructive_command(command))

    def test_wrappers_and_shell_payloads_do_not_hide_a_protected_write(self) -> None:
        cases = {
            "sudo -u root tee /etc/hosts": "protected_overwrite",
            "env -C /work /bin/mv a.txt /usr/a": "protected_overwrite",
            "bash -c 'cp a.txt /etc/a'": "protected_overwrite",
            "bash -c 'echo x >> /etc/passwd'": "protected_append",
            "bash -c 'echo hi' > /etc/motd": "protected_overwrite",
            "echo x >>/etc/passwd": "protected_append",
        }
        for command, rule in cases.items():
            with self.subTest(command=command):
                found = protected_write(command, workdir="/work")
                assert found is not None
                self.assertEqual(found.rule, rule)
        for command in ("sudo cp a b", "bash -c 'echo x >> /srv/app.log'"):
            with self.subTest(command=command):
                self.assertIsNone(protected_write(command, workdir="/work"))

    def test_long_options_find_recursive_chmod_and_refspec_push_are_destructive(self) -> None:
        cases = {
            "rm --recursive --force build": "rm_recursive_force",
            "rm -R build": "rm_recursive_force",
            "find / -delete": "find_delete",
            "find . -name '*.py' -exec /bin/rm {} +": "find_delete",
            "chmod -R 000 /": "recursive_permission_change_root",
            "git push origin +main": "git_push_force",
            "git push --mirror origin": "git_push_force",
        }
        for command, rule in cases.items():
            with self.subTest(command=command):
                found = destructive_command(command)
                assert found is not None
                self.assertEqual(found.rule, rule)
        for command in (
            "find . -name x",
            "chmod -R 755 ./build",
            "git push origin a+b",
            # A flag or word in another command, a quoted argument or a message is not
            # credited to the command before it.
            "rm out.txt && pip install --force-reinstall foo",
            "rm notes.md; npm ci --force",
            "git push origin main && echo +1",
            "git push origin main; echo +x",
            "git commit -m 'find x -delete later'",
            "echo find . -delete",
            "echo chmod -R 000 /",
        ):
            with self.subTest(command=command):
                self.assertIsNone(destructive_command(command))

    def test_tee_append_and_untracked_directory_changes_are_checked(self) -> None:
        cases = {
            "echo x | sudo tee -a /etc/hosts": "protected_append",
            'cd "$ROOT/etc" && echo x > hosts': "unresolved_target",
            "cd `echo /etc` && cp a hosts": "unresolved_target",
            "pushd /etc && echo x > hosts": "protected_overwrite",
            "popd && echo x > f": "unresolved_target",
            "cd - && echo x > f": "unresolved_target",
            "pushd +1 && echo x > f": "unresolved_target",
            "cd $HOME/x && cd /etc && echo x > hosts": "protected_overwrite",
        }
        for command, rule in cases.items():
            with self.subTest(command=command):
                found = protected_write(command, workdir="/work")
                assert found is not None
                self.assertEqual(found.rule, rule)
        for command in ("echo a | tee -a log.txt", "cd sub && echo x > f", "cd /tmp && echo x > f"):
            with self.subTest(command=command):
                self.assertIsNone(protected_write(command, workdir="/work"))


class ChainedRecorderBehaviourTests(unittest.TestCase):
    def test_head_digest_verifies_the_retained_page(self) -> None:
        recorder = ChainedRecorder()
        identity = ExecutionIdentity(tenant_id="tenant-reference", session_id="session-1")
        for index in range(3):
            recorder.publish(
                obs.ObservationBatch(
                    batch_id=f"batch-{index}",
                    observations=(
                        obs.Observation(
                            observation_id=f"observation-{index}",
                            occurred_at=datetime(2026, 1, 1, tzinfo=UTC),
                            scope=obs.ObservationScope(identity=identity, execution_id="run-1"),
                            payload=obs.EventObservation(name="reference.event"),
                        ),
                    ),
                )
            )
        verification = obs.verify_record_chain(
            recorder.records, anchor=obs.GENESIS_DIGEST, expected_head=recorder.head_digest
        )
        self.assertTrue(verification.valid)
        self.assertEqual(verification.verified_count, 3)

    def test_retention_capacity_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            ChainedRecorder(retention_capacity=0)


class JsonStorageBehaviourTests(unittest.TestCase):
    def test_a_directory_medium_survives_a_new_provider(self) -> None:
        unit = StorageUnitDescriptor(name="journal", version=1, tables=("entries",))
        with tempfile.TemporaryDirectory() as root:
            first = JsonStorage(DirectoryMedium(root))
            handle = asyncio.run(first.open_unit(unit))
            asyncio.run(first.put_record(handle, "entries", "a", {"step": (1, (2, "x"))}))
            second = JsonStorage(DirectoryMedium(root))
            snapshot = asyncio.run(second.load_all(asyncio.run(second.open_unit(unit))))
            self.assertEqual(snapshot.records("entries"), {"a": {"step": (1, (2, "x"))}})

    def test_an_undecodable_document_is_malformed(self) -> None:
        storage = JsonStorage()
        storage.corrupt("journal")
        with self.assertRaises(StorageError) as caught:
            asyncio.run(storage.open_unit(StorageUnitDescriptor(name="journal", version=1)))
        self.assertIs(caught.exception.reason, StorageFailure.MALFORMED_MEDIUM)


class DeclaredChainBehaviourTests(unittest.TestCase):
    def test_a_cooldown_holds_until_a_success_is_reported(self) -> None:
        provider = _model_selection()
        basic = ms.ModelReference(provider="provider-a", model="model-basic")
        request = ms.SelectionRequest(
            scope=ms.SelectionScope(identity=ExecutionIdentity(tenant_id="tenant-reference")),
            access=ms.AccessContext(),
            requirements=ms.ModelRequirements(),
        )
        decision = provider.select_model(request)
        self.assertEqual(decision.selected.descriptor.reference, basic)
        provider.report_outcome(
            ms.SelectionAttempt(
                selected=decision.selected,
                catalog_revision=decision.catalog_revision,
                occurred_at=datetime(2020, 1, 1, tzinfo=UTC),
                outcome=ms.AttemptOutcome(
                    succeeded=False,
                    category=ms.FailureCategory.RATE_LIMIT,
                    retryable=True,
                    retry_at=datetime(2020, 1, 1, 0, 1, tzinfo=UTC),
                ),
            )
        )
        self.assertIs(provider.availability(basic).state, ms.AvailabilityState.COOLDOWN)
        self.assertNotEqual(provider.select_model(request).selected.descriptor.reference, basic)
        provider.report_outcome(
            ms.SelectionAttempt(
                selected=decision.selected,
                catalog_revision=decision.catalog_revision,
                occurred_at=datetime(2020, 1, 1, 0, 2, tzinfo=UTC),
                outcome=ms.AttemptOutcome(succeeded=True),
            )
        )
        self.assertEqual(provider.select_model(request).selected.descriptor.reference, basic)


if __name__ == "__main__":
    unittest.main()
