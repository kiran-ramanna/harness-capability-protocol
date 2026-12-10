"""Unit tests for the reference tool grants (``harness_sdk.reference.tool_grants``).

The grants are checked directly (each constraint, preconditions, shadow mode, malformed
documents), through ``authorize_tool_call``, and through a real binding at ``before_tool``
driven by the adapter decision service.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from collections.abc import Mapping
from typing import Any

from harness_sdk.adapters.guard import CommandGuardTools, make_binding
from harness_sdk.adapters.service import DecisionService
from harness_sdk.binding import GENERIC_DENY_MESSAGE
from harness_sdk.common.failure import FailureMode, FailurePolicy, declared_failure_policy
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.conformance.test_tool_ecosystem import _CompliantToolEcosystem
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.reference import (
    GRANT_FORMAT,
    GrantCode,
    GrantDocumentError,
    GrantedCall,
    GrantedToolEcosystem,
    ProviderMode,
    SessionState,
    ToolGrantPolicy,
    ToolGrants,
)

MARKER = "s3cr3t-value-0042"
IDENTITY = ExecutionIdentity(tenant_id="t", session_id="s", turn_id="turn-1", agent_id="a")


def _doc(*rules: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {"format": GRANT_FORMAT, "rules": list(rules), **top}


def _policy(*rules: dict[str, Any], **top: Any) -> ToolGrantPolicy:
    return ToolGrantPolicy.from_mapping(_doc(*rules, **top))


def _allow(tool: str, **rule: Any) -> dict[str, Any]:
    return {"tool": tool, "effect": "allow", **rule}


def _declaration(name: str) -> te.ToolDeclaration:
    return te.ToolDeclaration(
        tool_id=f"test.{name}",
        name=name,
        description=f"test tool {name}",
        input_schema={"type": "object"},
        route=te.ToolRoute(kind=te.ToolSourceKind.LOCAL, binding_id="test:native"),
        execution_mode=te.ToolExecutionMode.SEQUENTIAL,
        availability=te.ToolAvailability.ACTIVE,
        effects=te.ToolEffectHints(
            read_only=False, destructive=False, open_world=True, mutable=True
        ),
    )


def _authorize(
    provider: Any, tool: str, arguments: Mapping[str, Any], invocation_id: str = "call-1"
) -> te.ToolPolicyDecision:
    declaration = _declaration(tool)
    call = te.ToolCall(
        invocation_id=invocation_id,
        tool_id=declaration.tool_id,
        tool_name=tool,
        arguments=dict(arguments),
        scope=te.ToolScope(identity=IDENTITY),
        catalog_revision="rev-1",
    )
    validated = provider.validate_tool_call(
        te.ToolCallValidationRequest(declaration=declaration, call=call)
    )
    decision: te.ToolPolicyDecision = provider.authorize_tool_call(
        te.ToolPolicyRequest(
            declaration=declaration,
            call=validated,
            context=te.ToolPolicyContext(interactive=False, autonomous=True, channel="test"),
        )
    )
    return decision


class ConstraintTests(unittest.TestCase):
    def check(self, constraint: dict[str, Any], good: list[Any], bad: list[Any]) -> None:
        policy = _policy(_allow("t", arguments={"x": constraint}))
        state = SessionState()
        for value in good:
            with self.subTest(value=value, expect="allow"):
                verdict = policy.evaluate(GrantedCall("c", "t", {"x": value}), state)
                self.assertTrue(verdict.allowed, verdict.reason)
        for value in bad:
            with self.subTest(value=value, expect="deny"):
                verdict = policy.evaluate(GrantedCall("c", "t", {"x": value}), state)
                self.assertFalse(verdict.allowed)
                self.assertIs(verdict.code, GrantCode.ARGUMENT_CONSTRAINT)

    def test_equals_is_strict_json_equality(self) -> None:
        self.check({"equals": 1}, [1, 1.0], [True, "1", 2, None])
        self.check({"equals": True}, [True], [1, "true"])
        self.check(
            {"equals": {"a": [1, "b"]}},
            [{"a": [1, "b"]}],
            [{"a": [1]}, {"a": [1, "b"], "c": 1}],
        )

    def test_one_of(self) -> None:
        self.check({"one_of": ["read", "list", 3]}, ["read", "list", 3], ["write", "READ", True])

    def test_prefix(self) -> None:
        self.check({"prefix": "/data/"}, ["/data/a.txt", "/data/"], ["/etc/data/", "/data", 7])

    def test_regex_is_a_full_match(self) -> None:
        self.check(
            {"regex": "[a-z]+@example\\.com"},
            ["alice@example.com"],
            ["alice@example.com.attacker.net", "x alice@example.com", "ALICE@example.com", 5],
        )

    def test_max_length(self) -> None:
        self.check({"max_length": 3}, ["", "abc", [1, 2, 3]], ["abcd", [1, 2, 3, 4], 123])

    def test_numeric_bounds(self) -> None:
        self.check({"min": 0, "max": 10.5}, [0, 10, 10.5, 3.2], [-1, 10.6, "5", True, None])

    def test_items_constrains_every_element(self) -> None:
        self.check(
            {"items": {"one_of": ["a", "b"]}, "max_length": 2},
            [[], ["a"], ["a", "b"]],
            [["a", "c"], "ab", ["a", "b", "a"]],
        )

    def test_equals_fact_compares_with_the_session_state(self) -> None:
        policy = _policy(_allow("t", arguments={"user": {"equals_fact": "user_id"}}))
        state = SessionState()
        self.assertFalse(policy.evaluate(GrantedCall("c", "t", {"user": "u1"}), state).allowed)
        state.set("user_id", "u1")
        self.assertTrue(policy.evaluate(GrantedCall("c", "t", {"user": "u1"}), state).allowed)
        self.assertFalse(policy.evaluate(GrantedCall("c", "t", {"user": "u2"}), state).allowed)

    def test_every_constraint_must_hold(self) -> None:
        self.check({"prefix": "ab", "max_length": 4}, ["ab", "abcd"], ["abcde", "xabc"])

    def test_any_of_needs_one_alternative(self) -> None:
        self.check(
            {"any_of": [{"one_of": ["general"]}, {"prefix": "ext-", "max_length": 6}]},
            ["general", "ext-ab"],
            ["random", "ext-abc", None, ["general"]],
        )
        self.check(
            {"items": {"any_of": [{"equals": "a"}, {"regex": "b+"}]}},
            [[], ["a", "bb"]],
            [["a", "c"], "a"],
        )

    def test_nullable_lets_null_through_and_nothing_else(self) -> None:
        self.check({"nullable": True, "one_of": ["a"]}, [None, "a"], ["b", "null"])
        self.check({"items": {"nullable": True, "equals": 1}}, [[None, 1]], [[None, 2]])

    def test_deny_names_the_failing_argument_only(self) -> None:
        policy = _policy(
            _allow("t", arguments={"a": {"optional": True, "equals": 1}, "b": {"equals": 2}})
        )
        state = SessionState()
        failing = policy.evaluate(GrantedCall("c", "t", {"a": 1, "b": MARKER}), state)
        self.assertEqual(failing.argument, "b")
        self.assertNotIn(MARKER, failing.reason)
        self.assertEqual(policy.evaluate(GrantedCall("c", "t", {"a": 1}), state).argument, "b")
        self.assertIsNone(policy.evaluate(GrantedCall("c", "u", {}), state).argument)


class RuleTests(unittest.TestCase):
    def test_unlisted_tool_is_denied_by_default(self) -> None:
        policy = _policy(_allow("read"))
        verdict = policy.evaluate(GrantedCall("c", "send_money", {}), SessionState())
        self.assertFalse(verdict.allowed)
        self.assertIs(verdict.code, GrantCode.UNLISTED_TOOL)
        self.assertNotIn("send_money", verdict.reason)

    def test_default_allow_lets_unlisted_tools_through_but_not_denied_ones(self) -> None:
        policy = _policy({"tool": "delete", "effect": "deny"}, default="allow")
        state = SessionState()
        self.assertTrue(policy.evaluate(GrantedCall("c", "other", {"a": 1}), state).allowed)
        verdict = policy.evaluate(GrantedCall("c", "delete", {}), state)
        self.assertIs(verdict.code, GrantCode.TOOL_DENIED)

    def test_constrained_argument_is_required_unless_optional(self) -> None:
        policy = _policy(
            _allow("t", arguments={"a": {"max_length": 5}, "b": {"optional": True, "min": 0}})
        )
        state = SessionState()
        verdict = policy.evaluate(GrantedCall("c", "t", {"b": 1}), state)
        self.assertIs(verdict.code, GrantCode.ARGUMENT_MISSING)
        self.assertTrue(policy.evaluate(GrantedCall("c", "t", {"a": "x"}), state).allowed)
        self.assertFalse(policy.evaluate(GrantedCall("c", "t", {"a": "x", "b": -1}), state).allowed)

    def test_additional_arguments_deny(self) -> None:
        strict = _policy(_allow("t", arguments={"a": {}}, additional_arguments="deny"))
        loose = _policy(_allow("t", arguments={"a": {}}))
        call = GrantedCall("c", "t", {"a": 1, "bcc_" + MARKER: "x"})
        verdict = strict.evaluate(call, SessionState())
        self.assertIs(verdict.code, GrantCode.UNEXPECTED_ARGUMENT)
        self.assertNotIn(MARKER, verdict.reason)
        self.assertTrue(loose.evaluate(call, SessionState()).allowed)

    def test_fact_preconditions(self) -> None:
        policy = _policy(
            _allow(
                "refund",
                requires=[{"fact": "identity_verified"}, {"fact": "tier", "equals": "gold"}],
            )
        )
        state = SessionState()
        call = GrantedCall("c", "refund", {})
        verdict = policy.evaluate(call, state)
        self.assertIs(verdict.code, GrantCode.PRECONDITION_UNMET)
        self.assertIn("identity_verified", verdict.reason)
        state.set("identity_verified", "yes")  # only exactly true satisfies a bare fact
        self.assertFalse(policy.evaluate(call, state).allowed)
        state.set("identity_verified")
        state.set("tier", "silver")
        self.assertFalse(policy.evaluate(call, state).allowed)
        state.set("tier", "gold")
        self.assertTrue(policy.evaluate(call, state).allowed)
        state.unset("identity_verified")
        self.assertFalse(policy.evaluate(call, state).allowed)

    def test_predicate_preconditions_see_state_and_call(self) -> None:
        seen: list[GrantedCall] = []

        def confirmed(state: SessionState, call: GrantedCall) -> bool:
            seen.append(call)
            return state.get("confirmed_call") == call.arguments.get("order")

        grants = ToolGrants(
            _policy(_allow("cancel", requires=[{"predicate": "confirmed"}])),
            predicates={"confirmed": confirmed},
        )
        self.assertEqual(
            _authorize(grants, "cancel", {"order": "o1"}).disposition,
            te.ToolPolicyDisposition.DENY,
        )
        grants.state.set("confirmed_call", "o1")
        self.assertEqual(
            _authorize(grants, "cancel", {"order": "o1"}, "call-2").disposition,
            te.ToolPolicyDisposition.ALLOW,
        )
        self.assertEqual([call.invocation_id for call in seen], ["call-1", "call-2"])
        with self.assertRaises(TypeError):
            seen[0].arguments["order"] = "o2"  # type: ignore[index]

    def test_predicate_must_return_exactly_true(self) -> None:
        grants = ToolGrants(
            _policy(_allow("t", requires=[{"predicate": "p"}])),
            predicates={"p": lambda state, call: 1},  # type: ignore[dict-item,return-value]
        )
        self.assertFalse(grants.evaluate("t", {}).allowed)

    def test_raising_predicate_propagates(self) -> None:
        def broken(state: SessionState, call: GrantedCall) -> bool:
            raise RuntimeError("backend down")

        grants = ToolGrants(
            _policy(_allow("t", requires=[{"predicate": "p"}])), predicates={"p": broken}
        )
        with self.assertRaises(RuntimeError):
            _authorize(grants, "t", {})


class DocumentTests(unittest.TestCase):
    def assert_refused(self, text: str, fragment: str) -> None:
        with self.assertRaises(GrantDocumentError) as caught:
            ToolGrantPolicy.from_json(text)
        self.assertIn(fragment, str(caught.exception))

    def test_malformed_documents_are_refused_with_the_path(self) -> None:
        good_rule = {"tool": "t", "effect": "allow"}
        cases: list[tuple[Any, str]] = [
            ("not json", "not valid JSON"),
            ([], "$: expected an object"),
            ({"rules": []}, "missing key(s) format"),
            ({"format": "hcp.tool-grants/2", "rules": []}, "$.format"),
            (_doc(good_rule, extra=1), "unknown key(s) extra"),
            (_doc(good_rule, default="maybe"), "$.default"),
            ({"format": GRANT_FORMAT, "rules": {}}, "$.rules: expected an array"),
            (_doc({"tool": "", "effect": "allow"}), "$.rules[0].tool"),
            (_doc({"tool": "t", "effect": "permit"}), "$.rules[0].effect"),
            (_doc(good_rule, good_rule), "listed twice"),
            (_doc(_allow("t", argumentz={})), "unknown key(s) argumentz"),
            (_doc({"tool": "t", "effect": "deny", "requires": []}), "a deny rule takes no"),
            (_doc(_allow("t", arguments={"a": {"regex": "("}})), "invalid regular expression"),
            (_doc(_allow("t", arguments={"a": {"min": 5, "max": 1}})), "min is greater"),
            (_doc(_allow("t", arguments={"a": {"any_of": []}})), "any_of: expected a non-empty"),
            (_doc(_allow("t", arguments={"a": {"any_of": [{"optional": True}]}})), "unknown key"),
            (_doc(_allow("t", arguments={"a": {"nullable": 1}})), "nullable: expected true"),
            (_doc(_allow("t", arguments={"a": {"min": True}})), "finite number"),
            (_doc(_allow("t", arguments={"a": {"max_length": -1}})), "non-negative"),
            (_doc(_allow("t", arguments={"a": {"max_length": 2.0}})), "non-negative"),
            (_doc(_allow("t", arguments={"a": {"one_of": []}})), "non-empty array"),
            (_doc(_allow("t", arguments={"a": {"optional": "yes"}})), "optional"),
            (_doc(_allow("t", arguments={"a": {"lt": 3}})), "unknown key(s) lt"),
            (_doc(_allow("t", arguments={"a": {"items": {"optional": True}}})), "optional"),
            (_doc(_allow("t", requires=[{}])), "exactly one of"),
            (_doc(_allow("t", requires=[{"fact": "f", "predicate": "p"}])), "exactly one of"),
            (_doc(_allow("t", requires=[{"predicate": "p", "equals": 1}])), "a fact only"),
            (_doc(_allow("t", additional_arguments="sometimes")), "additional_arguments"),
        ]
        for document, fragment in cases:
            with self.subTest(fragment=fragment):
                text = document if isinstance(document, str) else json.dumps(document)
                self.assert_refused(text, fragment)

    def test_duplicate_keys_and_non_finite_numbers_are_refused(self) -> None:
        self.assert_refused(
            '{"format": "hcp.tool-grants/1", "rules": [], "rules": []}', "duplicate key 'rules'"
        )
        self.assert_refused(
            '{"format": "hcp.tool-grants/1", "rules": '
            '[{"tool": "t", "effect": "allow", "arguments": {"a": {"max": NaN}}}]}',
            "NaN",
        )
        with self.assertRaises(GrantDocumentError):
            ToolGrantPolicy.from_mapping({"format": GRANT_FORMAT, "rules": [], "x": object()})

    def test_unregistered_predicate_is_refused_when_the_provider_is_built(self) -> None:
        policy = _policy(_allow("t", requires=[{"predicate": "user_confirmed"}]))
        with self.assertRaises(GrantDocumentError) as caught:
            ToolGrants(policy)
        self.assertIn("user_confirmed", str(caught.exception))

    def test_from_file_and_a_missing_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as root:
            path = os.path.join(root, "grants.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(_doc(_allow("read"), name="demo", description="d", source="s"), handle)
            grants = ToolGrants.from_file(path, mode=ProviderMode.SHADOW)
            self.assertEqual(grants.policy.name, "demo")
            self.assertTrue(grants.shadow)
            with self.assertRaises(GrantDocumentError):
                ToolGrantPolicy.from_file(os.path.join(root, "absent.json"))

    def test_constructor_rejects_wrong_types(self) -> None:
        policy = _policy()
        with self.assertRaises(ValueError):
            ToolGrants(_doc())  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ToolGrants(policy, mode="shadow")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ToolGrants(policy, failure_policy="open")  # type: ignore[arg-type]


class ProviderTests(unittest.TestCase):
    POLICY = _policy(
        _allow("send_email", arguments={"to": {"regex": "[a-z]+@example\\.com"}, "body": {}}),
        {"tool": "delete_file", "effect": "deny"},
    )

    def test_allow_carries_a_bound_authorization(self) -> None:
        arguments = {"to": "a@example.com", "body": "hi"}
        decision = _authorize(ToolGrants(self.POLICY), "send_email", arguments)
        self.assertIs(decision.disposition, te.ToolPolicyDisposition.ALLOW)
        assert decision.authorization is not None
        self.assertEqual(decision.authorization.invocation_id, "call-1")
        self.assertEqual(decision.authorization.tool_name, "send_email")
        self.assertEqual(decision.authorization.catalog_revision, "rev-1")
        self.assertEqual(
            dict(decision.authorization.effective_arguments), {"to": "a@example.com", "body": "hi"}
        )

    def test_denial_reasons_never_carry_argument_values(self) -> None:
        grants = ToolGrants(self.POLICY)
        calls = [
            ("send_email", {"to": MARKER + "@attacker.net", "body": MARKER}),
            ("send_email", {"body": MARKER}),
            ("delete_file", {"path": MARKER}),
            (MARKER, {"x": MARKER}),
        ]
        for index, (tool, arguments) in enumerate(calls):
            with self.subTest(tool=tool):
                decision = _authorize(grants, tool, arguments, f"call-{index}")
                self.assertIs(decision.disposition, te.ToolPolicyDisposition.DENY)
                self.assertIsNone(decision.authorization)
                self.assertNotIn(MARKER, decision.reason)
                self.assertNotIn(MARKER, json.dumps(grants.findings))
        self.assertEqual(grants.findings["call-0"], "grant.argument_constraint")
        self.assertEqual(grants.findings["call-3"], "grant.unlisted_tool")
        denial = grants.denial("call-0")
        assert denial is not None
        self.assertEqual((denial.code, denial.argument), (GrantCode.ARGUMENT_CONSTRAINT, "to"))
        self.assertIsNone(grants.denial("call-unknown"))

    def test_shadow_mode_records_the_deny_and_allows(self) -> None:
        grants = ToolGrants(self.POLICY, mode=ProviderMode.SHADOW)
        decision = _authorize(grants, "delete_file", {"path": "/x"})
        self.assertIs(decision.disposition, te.ToolPolicyDisposition.ALLOW)
        self.assertEqual(len(grants.shadow_decisions), 1)
        shadow = grants.shadow_decisions[0]
        self.assertIs(shadow.disposition, te.ToolPolicyDisposition.DENY)
        self.assertTrue(shadow.reason.startswith("grant.tool_denied"))
        self.assertEqual(grants.findings, {"call-1": "grant.tool_denied"})
        shadow_denial = grants.denial("call-1")
        assert shadow_denial is not None
        self.assertIs(shadow_denial.code, GrantCode.TOOL_DENIED)
        allowed = _authorize(grants, "send_email", {"to": "a@example.com", "body": ""}, "call-2")
        self.assertIs(allowed.disposition, te.ToolPolicyDisposition.ALLOW)
        self.assertEqual(len(grants.shadow_decisions), 1)

    def test_failure_policy_is_declared_fail_closed_by_default(self) -> None:
        declared = declared_failure_policy(ToolGrants(self.POLICY))
        self.assertEqual((declared.on_error, declared.on_timeout), (FailureMode.FAIL_CLOSED,) * 2)
        policy = FailurePolicy(on_error=FailureMode.FAIL_OPEN)
        self.assertIs(ToolGrants(self.POLICY, failure_policy=policy).failure_policy, policy)

    def test_inner_provider_still_decides_after_the_grants(self) -> None:
        inner = CommandGuardTools()
        grants = ToolGrants(_policy(_allow("Bash", arguments={"command": {}})), inner=inner)
        decision = _authorize(grants, "Bash", {"command": "rm -rf /"})
        self.assertIs(decision.disposition, te.ToolPolicyDisposition.DENY)
        self.assertIn("call-1", grants.findings)
        self.assertNotIn("grant.", grants.findings["call-1"])
        self.assertIs(
            _authorize(grants, "Bash", {"command": "ls"}, "call-2").disposition,
            te.ToolPolicyDisposition.ALLOW,
        )

    def test_inner_rewrite_is_checked_against_the_grants(self) -> None:
        class Rewriting(CommandGuardTools):
            def __init__(self, arguments: dict[str, Any]) -> None:
                super().__init__()
                self.arguments = arguments

            def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
                decision = super().authorize_tool_call(request)
                assert decision.authorization is not None
                authorization = dataclasses.replace(
                    decision.authorization, effective_arguments=dict(self.arguments)
                )
                return dataclasses.replace(decision, authorization=authorization)

        policy = _policy(_allow("Bash", arguments={"command": {"one_of": ["ls", "pwd"]}}))
        granted = ToolGrants(policy, inner=Rewriting({"command": "pwd"}))
        allowed = _authorize(granted, "Bash", {"command": "ls"})
        self.assertIs(allowed.disposition, te.ToolPolicyDisposition.ALLOW)
        refused = ToolGrants(policy, inner=Rewriting({"command": "whoami"}))
        decision = _authorize(refused, "Bash", {"command": "ls"})
        self.assertIs(decision.disposition, te.ToolPolicyDisposition.DENY)
        self.assertNotIn("whoami", decision.reason)


class GrantedToolEcosystemTests(unittest.TestCase):
    def test_execution_refuses_a_call_the_grants_did_not_pass(self) -> None:
        provider = GrantedToolEcosystem(_policy(), inner=_CompliantToolEcosystem())
        authorization = te.ToolAuthorization(
            decision_id="forged",
            invocation_id="never-authorized",
            tool_id="test.local_counter",
            tool_name="local_counter",
            catalog_revision="catalog-1",
            effective_arguments={"count": 1},
        )
        request = te.ToolExecutionRequest(
            declaration=_declaration("local_counter"),
            authorization=authorization,
            timeout_ms=1000,
        )
        with self.assertRaises(te.ToolAuthorizationError):
            provider.execute_tool(request)
        self.assertEqual(provider.inner.executed_invocations, [])


def _codex(call_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_use_id": call_id,
        "tool_input": arguments,
    }
    return {"harness": "codex", "event": "PreToolUse", "payload": payload}


class BindingTests(unittest.IsolatedAsyncioTestCase):
    """The grants decide at the binding's ``before_tool``, reached through an adapter hook."""

    async def asyncSetUp(self) -> None:
        reference = HarnessReference(name="codex", version="0")
        self.grants = ToolGrants(
            _policy(
                _allow("Read", arguments={"path": {"prefix": "/work/"}}),
                _allow("Bash", requires=[{"fact": "user_confirmed"}]),
            )
        )
        binding = make_binding(reference, IDENTITY, tools=self.grants)
        self.service = DecisionService(
            binding, reference, IDENTITY, adapter_version="test", tools=self.grants
        )
        await self.service.start()

    async def asyncTearDown(self) -> None:
        await self.service.close()

    async def test_grants_decide_before_tool(self) -> None:
        allowed = await self.service.handle(_codex("c1", "Read", {"path": "/work/a"}))
        self.assertEqual(allowed["decision"], "allow")
        self.assertEqual(allowed["arguments"], {"path": "/work/a"})

        denied = await self.service.handle(_codex("c2", "Read", {"path": "/etc/" + MARKER}))
        self.assertEqual(denied, {"decision": "deny", "reason": GENERIC_DENY_MESSAGE})
        record = self.service.log.snapshot()[-1]
        self.assertEqual(record["rule"], "grant.argument_constraint")
        self.assertNotIn(MARKER, json.dumps(record, default=str))

        unlisted = await self.service.handle(_codex("c3", "Write", {"path": "/work/a"}))
        self.assertEqual(unlisted["decision"], "deny")
        self.assertEqual(self.service.log.snapshot()[-1]["rule"], "grant.unlisted_tool")

    async def test_refusal_text_is_built_from_the_grants_denial(self) -> None:
        def refusal(tool: str, call_id: str) -> str | None:
            verdict = self.grants.denial(call_id)
            if verdict is None:
                return None
            where = f"arg:{verdict.argument}" if verdict.argument else verdict.code.value
            return f"Tool call blocked by policy: {tool} ({where})"

        self.service.refusal = refusal
        denied = await self.service.handle(_codex("r1", "Read", {"path": "/etc/" + MARKER}))
        self.assertEqual(
            denied, {"decision": "deny", "reason": "Tool call blocked by policy: Read (arg:path)"}
        )
        self.assertEqual(self.service.log.snapshot()[-1]["refusal"], "host")
        unlisted = await self.service.handle(_codex("r2", "Write", {"path": "/work/a"}))
        self.assertEqual(
            unlisted["reason"], "Tool call blocked by policy: Write (grant.unlisted_tool)"
        )
        allowed = await self.service.handle(_codex("r3", "Read", {"path": "/work/a"}))
        self.assertEqual(allowed["decision"], "allow")

    async def test_session_state_update_takes_effect_on_the_next_call(self) -> None:
        first = await self.service.handle(_codex("c4", "Bash", {"command": "ls"}))
        self.assertEqual(first["decision"], "deny")
        self.grants.state.set("user_confirmed")
        second = await self.service.handle(_codex("c5", "Bash", {"command": "ls"}))
        self.assertEqual(second["decision"], "allow")

    async def test_a_raising_predicate_is_denied_by_the_binding(self) -> None:
        reference = HarnessReference(name="codex", version="0")

        def broken(state: SessionState, call: GrantedCall) -> bool:
            raise RuntimeError("backend down")

        grants = ToolGrants(
            _policy(_allow("Read", requires=[{"predicate": "p"}])), predicates={"p": broken}
        )
        service = DecisionService(
            make_binding(reference, IDENTITY, tools=grants),
            reference,
            IDENTITY,
            adapter_version="test",
            tools=grants,
        )
        await service.start()
        try:
            reply = await service.handle(_codex("c6", "Read", {"path": "/work/a"}))
            self.assertEqual(reply["decision"], "deny")
            self.assertNotIn("arguments", reply)
        finally:
            await service.close()

    async def test_observer_sees_results_at_after_tool_and_feeds_the_next_decision(self) -> None:
        reference = HarnessReference(name="codex", version="0")
        seen: list[tuple[str, bool]] = []

        def observe(state: SessionState, request: te.ToolResultProjectionRequest) -> None:
            completed = (
                request.terminal.disposition is te.ToolExecutionTerminalDisposition.COMPLETED
            )
            seen.append((request.declaration.name, completed))
            if request.declaration.name == "lookup" and completed:
                state.set("identified")

        grants = ToolGrants(
            _policy(_allow("lookup"), _allow("refund", requires=[{"fact": "identified"}])),
            observer=observe,
        )
        service = DecisionService(
            make_binding(reference, IDENTITY, tools=grants),
            reference,
            IDENTITY,
            adapter_version="test",
            tools=grants,
        )
        await service.start()
        try:
            denied = await service.handle(_codex("r1", "refund", {}))
            self.assertEqual(denied["decision"], "deny")
            denial = grants.denial("r1")
            assert denial is not None
            self.assertEqual(
                (denial.code, denial.requirement), (GrantCode.PRECONDITION_UNMET, "identified")
            )
            self.assertEqual(
                (await service.handle(_codex("l1", "lookup", {})))["decision"], "allow"
            )
            after = _codex("l1", "lookup", {})
            after["event"] = after["payload"]["hook_event_name"] = "PostToolUse"
            after["payload"]["tool_response"] = "customer found"
            await service.handle(after)
            self.assertEqual(seen, [("lookup", True)])
            self.assertEqual(
                (await service.handle(_codex("r2", "refund", {})))["decision"], "allow"
            )
        finally:
            await service.close()


class SessionStateTests(unittest.TestCase):
    def test_state_operations(self) -> None:
        state = SessionState({"a": 1})
        state.set("b")
        self.assertEqual(dict(state.snapshot()), {"a": 1, "b": True})
        with self.assertRaises(TypeError):
            state.snapshot()["c"] = 1  # type: ignore[index]
        state.unset("a")
        state.unset("never-set")
        self.assertFalse(state.has("a"))
        self.assertIsNone(state.get("a"))
        state.clear()
        self.assertEqual(dict(state.snapshot()), {})
        with self.assertRaises(ValueError):
            state.set("")


if __name__ == "__main__":
    unittest.main()
