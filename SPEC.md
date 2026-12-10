# Harness Capability Protocol: binding specification

**Version:** 1.0-rc (release candidate) · **Status:** draft for freeze · **Date:** 2026-11-25

This document specifies the *binding*: how a harness hands control to a provider at fixed points in
an agent run, which decisions a provider can return, what happens when a provider fails, how the
run is recorded, and how it resumes after a crash. The provider contracts it builds on are the
`Protocol` classes in `harness_sdk`. Their docstrings are normative for each dimension. This
document is normative for the binding that connects those contracts to a harness.

The binding covers four dimensions: `control_safety` (with the tool-policy seam in
`tool_ecosystem`), `observability`, `durable_storage` and `model_selection`. The other dimensions
keep their own contracts and conformance kits. This specification makes no claim about them.

## 1. Conventions

The key words "MUST", "MUST NOT", "REQUIRED", "SHALL", "SHALL NOT", "SHOULD", "SHOULD NOT",
"RECOMMENDED", "MAY" and "OPTIONAL" are to be interpreted as described in RFC 2119 and RFC 8174 when,
and only when, they appear in all capitals.

Each normative requirement has an identifier in brackets, such as **[F-1]**. Section 11 maps every
MUST and MUST NOT requirement to a conformance test, or marks it untested.

All test identifiers are relative to `harness_sdk.conformance.` Run them with
`python -m unittest harness_sdk.conformance.<id>`.

The following terms are used throughout:

- **Harness:** the program that runs the agent loop, for example a coding-agent CLI.
- **Adapter:** the code that connects a harness's native extension mechanism to the binding.
- **Provider:** an implementation of one of the contracts above.
- **Binding:** the layer between adapter and providers that delivers events, resolves decisions and
  failures, records the outcome, and maintains the recovery journal.
- **Mandatory boundary:** an intervention point at which the deployment requires a decision, so that
  proceeding without one is a policy violation. Every point is mandatory unless the deployment
  declares otherwise.

## 2. Intervention points

A binding delivers events at six points.

| Point | When | Provider call | Decisions allowed |
|---|---|---|---|
| `before_tool` | A tool call has been proposed and validated, and has not run | `tool_ecosystem.authorize_tool_call` (after `validate_tool_call`) | allow, deny, rewrite, defer |
| `after_tool` | The tool has run; its result has not reached the model | `tool_ecosystem.project_tool_result`, then `control_safety.evaluate_content` | allow, deny, rewrite |
| `before_model` | A model request has been assembled and not yet sent | `control_safety.evaluate_content` at `ContentBoundary.MODEL_INPUT`, then `model_selection.select_model` | allow, deny, rewrite |
| `after_model` | A model response has arrived and has not been acted on | `control_safety.evaluate_content` at `ContentBoundary.MODEL_OUTPUT`, then `model_selection.report_outcome` | allow, deny, rewrite |
| `session_start` | A new session begins, before the first model call | `durable_storage.open_unit` for the journal; `observability.publish` of the start | allow, deny |
| `session_resume` | An interrupted session is resumed | `durable_storage.load_all`, then `journal_entries` | allow, deny |

The following requirements apply at each point:

- **[P-1]** A binding MUST deliver `before_tool` before the tool runs, and MUST NOT run the tool
  unless the resolved decision is allow or rewrite.
- **[P-2]** An allow or rewrite at `before_tool` MUST carry a `ToolAuthorization` bound to the
  invocation, the tool and the catalog revision it was decided against.
- **[P-3]** Tool-call authorization MUST go through `tool_ecosystem`. A `control_safety` provider
  MUST refuse a tool call presented to `authorize_action`.
- **[P-4]** A deny or rewrite at `after_tool` changes only what the model sees, because the tool
  has already run. A binding MUST NOT report an `after_tool` deny as having prevented the
  side effect.
- **[P-5]** A binding that claims the Model level (§8) MUST deliver `before_model` and
  `after_model` for every model request in the session. A harness that has no in-process
  model-call hook can meet this only through an endpoint proxy, such as a base-URL gateway.
- **[P-6]** On `session_resume`, a binding MUST replay the recovery journal (§6) before it
  delivers any other event.
- A binding SHOULD deliver `session_start` before the first model request, and it SHOULD record
  the harness name and version, the adapter version, and this specification's version.

## 3. Decisions

A provider returns exactly one of four decisions:

| Decision | Meaning | Contract spelling |
|---|---|---|
| `allow` | Proceed with the input unchanged | `ToolPolicyDisposition.ALLOW`, `ContentDisposition.ALLOW`, `ActionDisposition.ALLOW` |
| `deny` | Do not proceed | `ToolPolicyDisposition.DENY`, `ContentDisposition.BLOCK`, `ActionDisposition.DENY` |
| `rewrite` | Proceed with a replacement input | `ToolAuthorization.effective_arguments` on an allow; `ContentDisposition.REPLACE` |
| `defer` | Do not proceed yet; the decision is pending approval or a retry | `ToolPolicyDisposition.REQUIRE_APPROVAL`, `ToolPolicyDisposition.DEFER` |

The following requirements apply to decisions:

- **[D-1]** A decision MUST be exactly one of the four, and its payload MUST match it. A decision
  that carries the payload of another decision MUST be refused when it is constructed.
- **[D-2]** A rewrite MUST be delivered to the harness as a full replacement of the original input.
  A partial update (merge) MUST be normalised with `to_replacement(original, update, mode)` first.
  `RewriteMode.MERGE` is a shallow merge.
- **[D-3]** A rewrite MUST NOT mutate the original input. The replacement MUST be read-only.
- **[D-4]** `defer` is defined only at `before_tool`. A binding MUST NOT run the tool while the
  decision is deferred. Only a `DEFER` decision MAY carry `retry_after_ms`, and an approval MUST
  match the invocation it resolves.
- **[D-5]** When more than one source decides on the same event, the binding MUST combine them with
  the precedence deny > defer > rewrite > allow. Two different rewrites of the same event resolve
  to deny.
- **[D-6]** A deny returned to the model MUST NOT disclose the provider's internal reason.
- `defer` is deliberately absent from content and action decisions. Adding it to those
  enumerations would break consumers that handle every member. A content gate that needs
  approval returns deny, and the adapter MAY present that deny as a request for approval.

## 4. Failure semantics

A provider *fails* when it raises, returns something that is not a valid decision, or does not
answer within its deadline. Hook systems disagree on what a failure means. Some proceed, some
block, and some treat errors and timeouts differently (see §9). This specification removes the
choice from the harness.

- **[F-1]** A provider failure MUST resolve to deny unless the provider declared fail-open for
  that kind of failure. A provider that declares nothing is fail-closed for both errors and
  timeouts.
- **[F-2]** Errors and timeouts MUST be resolved independently, each according to its own
  declaration.
- **[F-3]** At a mandatory boundary, a failure MUST resolve to deny even if the provider declared
  fail-open.
- **[F-4]** A malformed failure declaration MUST be refused, not replaced by the default.
- **[F-5]** A decision produced by a failure MUST say so: it carries a finding with category
  `provider_failure` and code `provider_error` or `provider_timeout`.
- **[F-6]** Where the harness's own hook mechanism fails open by default, the adapter MUST either
  configure the harness to fail closed or report the affected point as not meeting [F-1].
- **[F-7]** A binding MUST record every decision that a failure produced (§5).

A provider declares its policy with a `failure_policy` attribute of type `FailurePolicy`
(`on_error`, `on_timeout`, `timeout_ms`), which `declared_failure_policy(provider)` reads. The
helper `content_decision_on_failure(policy, fault, decision_id=..., mandatory=...)` applies
[F-1] to [F-5] for content decisions.

A binding MAY run a provider in *shadow* mode. In that mode the binding records the decision and
then delivers allow. A shadow-mode run does not meet [P-1] or [F-1], and it MUST be recorded as
shadow.

## 5. Record format

A binding records each event and its decision as an observation. Retained observations form a
hash chain.

- **[R-1]** A provider that claims the Record level (§8) MUST chain every retained record. Each
  `RecordedObservation` carries `digest` and `previous_digest`.
- **[R-2]** `digest` MUST be the lowercase hexadecimal SHA-256 of the record's canonical form.
  The canonical form is the UTF-8 encoding of the JSON Canonicalization Scheme (RFC 8785)
  serialisation of the object `{"admitted_at", "observation", "previous_digest", "sequence"}`,
  after values are mapped to JSON as follows:
  - A record becomes an object of its fields.
  - An enumeration becomes its value.
  - A timestamp MUST be timezone-aware. It becomes the string `YYYY-MM-DDTHH:MM:SS.ffffffZ`,
    converted to UTC, always with six fraction digits.
  - A decimal becomes a string in plain notation (no exponent) that keeps its recorded digits.
  - A tuple becomes an array. A set becomes an array sorted by the UTF-8 bytes of each element's
    canonical serialisation.
  - An integer becomes an exact decimal integer token. RFC 8785 limits integers to 2^53; this
    form writes larger integers exactly instead of rounding them.
  - A float becomes the RFC 8785 number form. NaN and infinities are refused.

  As RFC 8785 requires, object keys are sorted by UTF-16 code unit, and strings are escaped by
  its rules. `record_digest` and `canonical_bytes` in
  `harness_sdk.substitution.observability.chain` are the reference implementation. A fixed
  record with its digest, reproduced independently in JavaScript, is in the conformance tests.
- **[R-3]** The first record a provider admits MUST have `previous_digest` equal to
  `GENESIS_DIGEST` (64 zeros). Each later record MUST carry the digest of the record admitted
  before it.
- **[R-4]** A verifier MUST reject a page in which a record was altered, removed or reordered
  *inside* the page, and MUST report the sequence number of the first broken record. Given a head
  digest published independently of the page (`expected_head`), a verifier MUST also reject a
  page whose last digest differs from that head. This catches records cut from the end of the
  page, and a history rewritten from genesis. Without such a head, cutting the end of a page
  cannot be detected. `verify_record_chain` is the reference implementation.
- **[R-5]** A record without a digest MUST NOT be reported as verified.
- **[R-6]** Replay MUST preserve admission order and MUST report a retention gap. A page that
  follows a gap verifies only against a digest the reader already trusts (`anchor`).
- **[R-7]** Publication MUST be ordered and idempotent, and MUST NOT retain a reference to the
  caller's input.
- **[R-8]** Records MUST NOT carry prompt or response content, credentials, or free-form identity
  fields outside the observability schema.
- **[R-9]** A binding MUST record, for every event, the point, the resolved decision, whether a
  failure produced it, and whether it was shadow.

The chain proves integrity, not authenticity. A deployment that needs more SHOULD publish the
latest digest outside the provider, and verify each page against it as `expected_head`. It
SHOULD also verify against the digest it last trusted as `anchor`.

## 6. Recovery journal

A recovery journal is an append-only table in a `durable_storage` unit. A binding writes to it so
that a crash between deciding on a side effect and observing its result does not repeat the
side effect on resume.

- **[J-1]** Journal keys MUST be produced by `journal_key(sequence)`: the sequence number as a
  20-digit, zero-padded decimal. Key order and sequence order are therefore the same. A sequence
  number that is negative, not an integer, or does not fit MUST be refused.
- **[J-2]** A journal entry MUST be durable once its write resolves.
- **[J-3]** A binding MUST write the journal entry for a side-effecting tool call before it runs
  the tool, and MUST write the outcome entry after the tool returns.
- **[J-4]** On resume, entries MUST be replayed in ascending sequence order, read with
  `journal_entries`. The binding MUST NOT rely on the order in which a snapshot iterates (obligation
  O10 of `durable_storage`).
- **[J-5]** Writing the same journal entry twice MUST leave one entry. This is what makes replay
  idempotent.
- **[J-6]** A journal table that holds a key which is not a journal key MUST be refused, not
  skipped.
- **[J-7]** On resume, a binding MUST NOT run again a side effect whose intent entry has no
  outcome entry, unless the provider confirms that the effect did not happen. The binding MUST
  report such an effect as indeterminate.
- **[J-8]** A storage unit opened with a different version MUST be refused, not migrated, and the
  stored data MUST survive the refusal.
- **[J-9]** A storage unit MUST have at most one open handle.

## 7. Model selection and fallback

- **[M-1]** A fallback plan MUST exclude targets already attempted and MUST preserve the declared
  order.
- **[M-2]** Running out of fallback targets, finding no eligible model, or receiving an unknown
  explicit selector MUST be reported as a typed failure. The binding MUST NOT silently substitute
  another model.
- **[M-3]** A reported outcome, including `FailureCategory.TIMEOUT`, MUST affect later
  availability and selection.
- **[M-4]** At `before_model`, content MUST be evaluated at `ContentBoundary.MODEL_INPUT`. At
  `after_model`, content MUST be evaluated at `ContentBoundary.MODEL_OUTPUT`.

## 8. Conformance levels

Levels are cumulative from Core. An implementation claims a set of levels, for example
"Core + Rewrite + Record".

| Level | Requires | Adds |
|---|---|---|
| **Core** | P-1, P-2, P-3, P-4, P-6, D-1, D-3, D-4, D-5, D-6, F-1 to F-7, R-7, R-8, R-9 | Tool-boundary enforcement with declared failure semantics |
| **Rewrite** | Core, D-2 | Argument and content rewrite as full replacement |
| **Model** | Core, P-5, M-1 to M-4 | Model-call interception and declared fallback |
| **Record** | Core, R-1 to R-6 | Hash-chained, verifiable record |
| **Recover** | Core, J-1 to J-9 | Recovery journal and idempotent resume |

- **[L-1]** An implementation MUST NOT claim a level unless it passes every test listed for that
  level in §11, and it MUST state which of that level's requirements are untested.
- **[L-2]** A provider that implements only a core `Protocol` MUST still pass the core suite of
  its dimension's kit, and MUST NOT be counted as implementing an extension.

## 9. Versioning and compatibility

- This specification uses semantic versioning, independent of the package version. This document is
  `1.0-rc`, and 1.0 is tagged at the freeze.
- **[V-1]** A change that removes a requirement, changes what a requirement means, or adds a
  member to a closed enumeration MUST increase the major version.
- **[V-2]** A new field, decision attribute or helper MUST be optional, and its default MUST keep
  existing providers conforming. The corrections recorded in `CHANGELOG.md` under "Unreleased"
  follow this rule. Each is opt-in, and each defaults to the behaviour that providers already had.
- **[V-3]** A binding MUST record the specification version it implements (see [R-9] and
  `session_start`).
- **[V-4]** An importer of a foreign policy format (§10.2) MUST refuse a version it does not know,
  and MUST report every element it cannot map rather than drop it.
- After the freeze, a change that a held-out harness forces is allowed. It is published as a
  minor or major version according to [V-1], and it is recorded with the reason.

## 10. Mappings

These mappings describe how existing hook contracts correspond to this binding. Statements come
from the primary sources cited. Anything not confirmed in those sources is marked **[UNVERIFIED]**.

### 10.1 Claude Code hooks

Sources:

- Hooks reference: https://code.claude.com/docs/en/hooks.md
- Headless mode: https://code.claude.com/docs/en/headless.md
- LLM gateway: https://code.claude.com/docs/en/llm-gateway.md
- Agent SDK sessions: https://code.claude.com/docs/en/agent-sdk/sessions.md

| Binding | Claude Code | Notes |
|---|---|---|
| `before_tool` allow / deny | `PreToolUse` with `hookSpecificOutput.permissionDecision` `allow` / `deny`; exit code 2 blocks | — |
| `before_tool` defer | `permissionDecision` `ask` (approval) or `defer` | Claude Code's precedence is `deny` > `defer` > `ask` > `allow`, which agrees with [D-5]. The detailed behaviour of `defer` in headless runs is **[UNVERIFIED]** |
| `before_tool` rewrite | `updatedInput` | Full replacement, which is `RewriteMode.REPLACE` |
| `after_tool` rewrite | `PostToolUse` with `updatedToolOutput` | "only changes what Claude sees. The tool has already run". This matches [P-4] |
| `before_model` / `after_model` | None of the 34 hook events fires per model request. `PreModelSwitch` concerns switching the session model | Reachable only through the `ANTHROPIC_BASE_URL` gateway, which must speak the Anthropic Messages format. Anthropic does not support routing Claude Code to non-Claude models. Model-level conformance is therefore gateway-only |
| `session_start` | `SessionStart` event **[UNVERIFIED]** | The research behind this mapping counts 34 hook events but does not confirm the name or payload of a session-start event |
| `session_resume` | `--continue`, `--resume <id>`; Agent SDK `resume` and fork | Resume leaves an interrupted turn unless `CLAUDE_CODE_RESUME_INTERRUPTED_TURN=1`. SDK sessions "persist the conversation, not the filesystem". A side effect needs the journal ([J-7]) |
| Failure | "On most events, when a hook fails or times out, Claude Code still carries out the action", unless `onFailure: "block"` is set (v2.1.295 or later) | Fail-open by default. [F-6] requires the adapter to set `onFailure: "block"` |
| Bypass | `--bare` skips hooks: "Hooks still don't run in bare mode". It is announced to become the default for `-p` | A run under `--bare` has no binding, so it fails [P-1] and is not conforming |

The following harnesses also accept Claude Code-style hooks, but they diverge on rewrite. Crush
treats `updated_input` as "a shallow-merge patch … rather than a full replacement"
(https://raw.githubusercontent.com/charmbracelet/crush/main/docs/hooks/README.md). Copilot CLI uses
`modifiedArgs` and `modifiedResult` (https://docs.github.com/en/copilot/reference/hooks-reference).
An adapter for either harness normalises with `RewriteMode.MERGE` or `REPLACE` ([D-2]).

### 10.2 Microsoft Agent Control Specification (ACS) 0.5.0-alpha.1

Sources:

- Specification: https://github.com/responsibleai/agent-control-spec/blob/main/spec/SPECIFICATION.md
  (commit `b11ae38b1bd5`; status Draft)
- Manifest schema: https://github.com/responsibleai/agent-control-spec/blob/main/spec/schema/manifest.schema.json
- README: https://github.com/responsibleai/agent-control-spec/blob/main/README.md
- agent-hooks: https://github.com/responsibleai/agent-hooks (commit `96e8e369bd82`; spec 0.1, Beta)
- Agent Governance Toolkit (AGT): https://github.com/microsoft/agent-governance-toolkit/tree/main/policy-engine
  (commit `3233be233881`)

ACS is "a stateless, deterministic policy decision runtime ... built on the agent-hooks control
contract", and it "computes verdicts and nothing else". An ACS policy therefore takes the place of
a decision provider. The binding supplies delivery, failure semantics, the record and recovery
around it.

| Binding | ACS 0.5.0-alpha.1 | Notes |
|---|---|---|
| allow | `allow` | — |
| deny | `deny` | — |
| rewrite | `transform` | Delivered as a full replacement ([D-2]) |
| defer | escalation, expressed as a liftable `deny` | Maps to `REQUIRE_APPROVAL`. Until the deny is lifted, the tool does not run ([D-4]) |
| failure | — | AGT ships `fail_closed_error_parity.json` conformance cases. That ACS itself mandates fail-closed is **[UNVERIFIED]**. The binding applies [F-1] regardless |

The intervention points of 0.5.0-alpha.1 are **[UNVERIFIED]**. agent-hooks 0.1 defines eight
interception points. A June 2026 announcement named `agent_startup`, `input`, `pre_model_call`,
`post_model_call`, `pre_tool_call`, `post_tool_call`, `output` and `agent_shutdown`. That
announcement also listed the outdated verdict set allow, warn, deny, escalate, so the names may
have changed. If the names hold, they map as follows:

- `pre_tool_call` and `post_tool_call` map to `before_tool` and `after_tool`.
- `pre_model_call` and `post_model_call` map to `before_model` and `after_model`.
- `agent_startup` maps to `session_start`.
- `input` and `output` map to content evaluation at `ContentBoundary.REQUEST_INPUT` and
  `OUTBOUND_DELIVERY`. Neither is one of the six intervention points.
- `agent_shutdown` maps to no intervention point. Its nearest equivalent is the observability
  `close`.

**Manifest import (planned).** A loader that reads an ACS manifest is planned; it is not part of
this release. The manifest schema requires `agent_control_specification_version` to be
`0.4.0-alpha.1` or `0.5.0-alpha.1`. The loader will:

- refuse any other version ([V-4]);
- translate each policy into a decision provider for the points it names;
- report every point, verdict or field it cannot map ([V-4]), rather than drop it.

Policy-language details beyond the manifest's required version field are **[UNVERIFIED]**. The
two specifications also differ in what their conformance tests check. ACS conformance checks
verdict parity across its SDKs. agent-hooks conformance checks that a host adapter handles
verdicts under a mocked model and tools. This specification's levels test the bound property in
the harness.

### 10.3 MCP Interceptors (SEP-1763)

Sources:

- Working group charter: https://modelcontextprotocol.io/community/working-groups/interceptors
- Proposal: https://github.com/modelcontextprotocol/modelcontextprotocol/issues/1763

The charter lists SEP-1763 as Draft and its Go and C# reference implementations as "In Progress".
It names "Client-specific hook implementation details" as out of scope. (The GitHub issue itself
shows "closed"; this document cites the charter's status.)

SEP-1763 intercepts MCP operations at the protocol level. This binding is the host-side half.

| Binding | SEP-1763 | Notes |
|---|---|---|
| `before_tool` / `after_tool` | Interception of MCP requests and responses | Covers MCP-served tools only. Built-in harness tools never cross MCP |
| `before_model` / `after_model` | — | Whether interceptors cover sampling requests is **[UNVERIFIED]** |
| decisions and mutation | — | Interceptor verdict and mutation semantics are **[UNVERIFIED]** until the proposal is final |
| `session_start` / `session_resume` | — | Out of scope for interceptors |

A provider written to this specification SHOULD be expressible as an MCP interceptor for
MCP-served tools once SEP-1763 is final. Any mismatch found then is recorded as a specification
deficiency.

## 11. Requirement-to-test map

Every MUST or MUST NOT requirement above is listed here with the test that checks it. A
requirement that is not checked yet reads "untested (planned)". Tests named
`test_binding_runtime` check the binding runtime (`harness_sdk.binding`) over the reference
providers, without a harness. Tests named `test_adapters` check the shipped harness adapters
(`harness_sdk.adapters`), also without a harness: for [F-6], each hook that would otherwise fail
open must block on every failure it can see. That a real harness then honours the block is shown
by the opt-in end-to-end run (`python -m harness_sdk.adapters.e2e`) and by the binding-level
probes (`hcp conform`, `harness_sdk.conformance.binding`), which run real harnesses against a
side-effect oracle. Tests named `test_binding_conformance` run those probes in the kit against a
bundled fake harness. [P-5] is checked there through the kit's endpoint proxy (`ModelGate`),
which delivers `before_model` and `after_model` for every model request. On real harnesses the
`model_interception` probe shows that the harness routes all its model traffic through the
configured base URL, so that proxy sees every request; it does not show that the shipped
adapters bind the Model level (they bind the Tool level). The `alternate_tool_path` probe runs a
local file-write tool on each pinned harness (OpenClaw `write`, Hermes `write_file`, Codex
`apply_patch`), turned on in the probe run's own install, and checks the adapter saw the write;
on a harness where no write tool can be offered it reports the write path as untested. [V-4] waits for the policy importer (§10.2). Requirements about
process rather than behaviour ([L-1], [V-1]) are checked when changes are reviewed; until a
mechanical check exists, they are also marked untested.

| Req. | Test(s) |
|---|---|
| P-1 | `test_binding_runtime.ToolGateTests.test_a_tool_runs_only_on_allow_or_rewrite`; `test_binding_runtime.ToolGateTests.test_the_tool_runs_with_the_rewritten_arguments`; `test_binding_runtime.JournalTests.test_a_concurrent_duplicate_invocation_runs_once` |
| P-2 | `test_tool_ecosystem.ToolEcosystemBindingTests.test_authorization_is_bound_to_tool_and_catalog_revision`; `test_binding_runtime.FailureSemanticsTests.test_an_unbound_authorization_is_a_failure_not_an_allow` |
| P-3 | `test_control_safety.ControlSafetyReferenceAdapterTests.test_tool_calls_are_rejected_at_the_tool_ecosystem_ownership_seam` |
| P-4 | `test_binding_runtime.ToolGateTests.test_an_after_tool_deny_is_not_reported_as_preventing_the_side_effect` |
| P-5 | `test_binding_conformance.ModelInterceptionTests.test_every_model_request_gets_before_and_after_model` |
| P-6 | `test_binding_runtime.SessionOrderTests.test_resume_replays_the_journal_before_any_other_event`; `test_binding_runtime.SessionOrderTests.test_events_before_the_session_opens_are_denied_without_a_decision` |
| D-1 | `test_control_safety.ControlSafetyBindingTests.test_terminal_decision_shapes_reject_ambiguous_payloads`; `test_tool_ecosystem.ToolEcosystemBindingTests.test_terminal_payload_matches_disposition` |
| D-2 | `test_control_safety.RewriteSemanticsTests.test_replace_discards_omitted_keys`; `test_control_safety.RewriteSemanticsTests.test_merge_keeps_omitted_keys_and_is_shallow`; `test_control_safety.RewriteSemanticsTests.test_an_unknown_mode_is_refused` |
| D-3 | `test_control_safety.RewriteSemanticsTests.test_the_result_is_read_only`; `test_tool_ecosystem.CompliantToolEcosystemConformance.test_validation_normalizes_without_mutating_and_rejects_invalid` |
| D-4 | `test_tool_ecosystem.ToolEcosystemBindingTests.test_retry_delay_is_only_valid_for_deferred_policy`; `test_tool_ecosystem.CompliantToolEcosystemConformance.test_approval_blocks_authorization_until_matching_approval`; `test_tool_ecosystem.ToolEcosystemBindingTests.test_approval_response_is_bound_to_invocation` |
| D-5 | `test_binding_runtime.DecisionCombinationTests.test_precedence_is_deny_then_defer_then_rewrite_then_allow`; `test_binding_runtime.DecisionCombinationTests.test_two_different_rewrites_resolve_to_deny`; `test_binding_runtime.DecisionCombinationTests.test_the_harness_decision_is_combined_with_the_providers` |
| D-6 | `test_control_safety.ControlSafetyReferenceAdapterTests.test_content_gate_blocks_without_disclosing_internal_reason` |
| F-1 | `test_control_safety.FailureSemanticsTests.test_an_undeclared_provider_is_fail_closed_for_errors_and_timeouts`; `test_control_safety.FailureSemanticsTests.test_a_failure_resolves_to_block_when_fail_closed`; `test_control_safety.ControlSafetyFixtureDiscriminationTests.test_fixture_rejects_fail_open_content_gate_for_the_right_reason`; `test_binding_runtime.FailureSemanticsTests.test_a_provider_error_fails_closed`; `test_binding_runtime.FailureSemanticsTests.test_an_asynchronous_timeout_fails_closed`; `test_binding_runtime.FailureSemanticsTests.test_a_late_synchronous_answer_is_a_timeout` |
| F-2 | `test_control_safety.FailureSemanticsTests.test_errors_and_timeouts_are_declared_independently` |
| F-3 | `test_control_safety.FailureSemanticsTests.test_fail_open_is_honoured_only_off_a_mandatory_boundary`; `test_binding_runtime.FailureSemanticsTests.test_declared_fail_open_is_honoured_only_off_a_mandatory_point` |
| F-4 | `test_control_safety.FailureSemanticsTests.test_a_malformed_policy_is_refused`; `test_control_safety.ControlSafetyReferenceAdapterTests.test_declared_failure_policy_is_well_formed`; `test_control_safety.ControlSafetyFixtureDiscriminationTests.test_fixture_rejects_a_malformed_failure_declaration` |
| F-5 | `test_control_safety.FailureSemanticsTests.test_a_failure_resolves_to_block_when_fail_closed`; `test_control_safety.FailureSemanticsTests.test_fail_open_is_honoured_only_off_a_mandatory_boundary` |
| F-6 | `test_adapters.CodexHookFailClosedTest.test_no_url_blocks`; `test_adapters.CodexHookFailClosedTest.test_service_down_blocks`; `test_adapters.CodexHookFailClosedTest.test_timeout_blocks`; `test_adapters.CodexHookFailClosedTest.test_http_error_and_malformed_replies_block`; `test_adapters.CodexHookFailClosedTest.test_bad_input_blocks`; `test_adapters.HermesPluginFailClosedTest.test_failures_block`; `test_adapters.HermesPluginFailClosedTest.test_failures_withhold_the_result` |
| F-7 | `test_binding_runtime.FailureSemanticsTests.test_every_decision_a_failure_produced_is_recorded`; `test_binding_runtime.FailureSemanticsTests.test_a_failed_record_denies_in_enforce_mode`; `test_binding_runtime.FailureSemanticsTests.test_a_raising_resolver_or_factory_fails_closed_and_is_recorded` |
| R-1 | `test_observability.CompliantObservabilityConformance.test_retained_records_are_hash_chained`; `test_observability.RecordChainTests.test_a_provider_claiming_chaining_with_unchained_records_is_rejected` |
| R-2 | `test_observability.RecordChainTests.test_the_digest_is_deterministic`; `test_observability.RecordChainTests.test_digest_fields_are_set_together_and_well_formed`; `test_observability.CanonicalFormTests.test_a_fixed_record_has_a_fixed_digest`; `test_observability.CanonicalFormTests.test_numbers_use_the_rfc_8785_form`; `test_observability.CanonicalFormTests.test_timestamps_and_decimals_have_one_spelling`; `test_observability.CanonicalFormTests.test_keys_sort_by_utf16_code_units` |
| R-3 | `test_observability.RecordChainTests.test_an_untouched_chain_verifies_from_genesis` |
| R-4 | `test_observability.RecordChainTests.test_an_altered_record_is_detected`; `test_observability.RecordChainTests.test_a_removed_record_is_detected`; `test_observability.RecordChainTests.test_reordering_is_detected`; `test_observability.RecordChainTests.test_a_page_cut_at_its_end_is_detected_only_against_a_published_head`; `test_observability.RecordChainTests.test_a_rewritten_history_is_detected_against_a_published_head` |
| R-5 | `test_observability.RecordChainTests.test_an_unchained_record_makes_no_claim_and_fails_verification` |
| R-6 | `test_observability.CompliantObservabilityConformance.test_replay_preserves_order_and_reports_retention_gap`; `test_observability.RecordChainTests.test_a_page_after_a_gap_verifies_against_a_trusted_anchor_only`; `test_observability.ObservabilityDiscriminationTests.test_known_bad_adapter_is_rejected_for_replay_order` |
| R-7 | `test_observability.CompliantObservabilityConformance.test_publication_is_ordered_idempotent_and_input_fresh` |
| R-8 | `test_observability.ObservabilityBindingTests.test_records_are_frozen_and_reject_sensitive_dimensions`; `test_observability.ObservabilityBindingTests.test_all_six_identity_fields_are_forbidden_as_free_form_keys`; `test_observability.ObservabilityBindingTests.test_model_call_reuses_selection_outcome_without_content_fields` |
| R-9 | `test_binding_runtime.RecordTests.test_every_event_records_point_decision_failure_and_shadow`; `test_binding_runtime.RecordTests.test_a_shadow_event_is_recorded_as_shadow` |
| J-1 | `test_durable_storage.RecoveryJournalTests.test_journal_keys_sort_in_sequence_order`; `test_durable_storage.RecoveryJournalTests.test_an_invalid_sequence_is_refused` |
| J-2 | `test_durable_storage.ContractTests.test_a_resolved_write_survives_reopening` |
| J-3 | `test_binding_runtime.JournalTests.test_the_intent_is_durable_before_the_tool_runs_and_the_outcome_after`; `test_binding_runtime.JournalTests.test_an_out_of_process_tool_gets_its_outcome_at_after_tool`; `test_binding_runtime.JournalTests.test_a_failed_intent_write_denies_the_call`; `test_binding_runtime.JournalTests.test_concurrent_intents_are_journaled_at_distinct_keys`; `test_binding_runtime.SessionOrderTests.test_a_journal_that_cannot_be_loaded_opens_no_session_in_any_mode` |
| J-4 | `test_durable_storage.RecoveryJournalTests.test_entries_written_out_of_order_replay_in_order_after_reopen` |
| J-5 | `test_durable_storage.RecoveryJournalTests.test_replaying_an_entry_twice_is_idempotent`; `test_durable_storage.ContractTests.test_a_put_overwrites_an_existing_key` |
| J-6 | `test_durable_storage.RecoveryJournalTests.test_a_table_holding_a_non_journal_key_is_refused` |
| J-7 | `test_binding_runtime.JournalTests.test_an_unfinished_side_effect_is_indeterminate_and_not_run_again`; `test_binding_runtime.JournalTests.test_a_side_effect_confirmed_not_run_may_run_again`; `test_binding_runtime.SessionOrderTests.test_a_shadow_start_over_a_non_empty_journal_does_not_overwrite_it` |
| J-8 | `test_durable_storage.ContractTests.test_a_version_mismatch_is_refused_not_reconciled`; `test_durable_storage.ContractTests.test_a_version_mismatch_does_not_destroy_the_stored_data` |
| J-9 | `test_durable_storage.ContractTests.test_opening_the_same_unit_twice_is_refused` |
| M-1 | `test_model_selection.CompliantModelSelectionConformance.test_fallback_excludes_attempted_targets_and_preserves_order` |
| M-2 | `test_model_selection.CompliantModelSelectionConformance.test_fallback_exhaustion_is_a_typed_failure`; `test_model_selection.CompliantModelSelectionConformance.test_no_eligible_model_is_a_typed_failure`; `test_model_selection.CompliantModelSelectionConformance.test_unknown_explicit_selector_is_not_silently_replaced` |
| M-3 | `test_model_selection.CompliantModelSelectionConformance.test_outcome_changes_subsequent_availability_and_selection`; `test_model_selection.CompliantModelSelectionConformance.test_a_timeout_outcome_changes_subsequent_selection` |
| M-4 | `test_binding_runtime.ModelBoundaryTests.test_before_model_evaluates_at_model_input`; `test_binding_runtime.ModelBoundaryTests.test_after_model_evaluates_at_model_output` |
| L-1 | untested (planned) |
| L-2 | `test_observability.CoreOnlyObservabilityConformance.test_core_only_provider_runs_the_core_suite_without_error`; `test_control_safety.CoreAndExtensionSplitTests.test_core_only_does_not_satisfy_an_extension` |
| V-1 | untested (planned) |
| V-2 | `test_observability.CoreOnlyObservabilityConformance.test_core_only_provider_runs_the_core_suite_without_error`; `test_control_safety.FailureSemanticsTests.test_an_undeclared_provider_is_fail_closed_for_errors_and_timeouts` |
| V-3 | `test_binding_runtime.RecordTests.test_session_start_records_harness_adapter_and_spec_version` |
| V-4 | untested (planned) |

Summary: 47 numbered requirements, each with at least one MUST or MUST NOT. 44 are mapped to
existing tests; 3 are untested (planned): [L-1], [V-1] and [V-4].

Notes on [F-6] for the shipped adapters (`harness_sdk.adapters`):

- Codex runs a call when its hook crashes or times out, so the Codex hook exits 2 on every
  failure it can see, inside a deadline below the configured hook timeout. If Codex cannot
  start the hook process at all, Codex runs the call: there is no backstop for that case.
- OpenClaw runs `after_tool_call` as an observer, so its `after_tool` point is observe-only: the
  binding decides and records it, but an after-point deny or rewrite is not enforced and the
  model sees the tool's own result. The synchronous `tool_result_persist` hook was probed and
  did not change what the model saw in the running turn. The point is reported here, as [F-6]
  allows, and as `AFTER_ENFORCED = False` in the adapter. On Codex (`PostToolUse` exit 2 with the
  allowed content) and Hermes (`transform_tool_result`) the after point is enforced.
- The Hermes adapter also delivers each turn's user input to `before_model` from Hermes's
  `pre_llm_call` hook. Hermes lets that hook neither block nor replace the request, and it
  fires once per turn, not per model request, so the delivery is observe-only and the adapter
  still binds the Tool level, not the Model level.

One MUST sits outside the numbered requirements: recording a shadow-mode run as shadow (§4).
It is part of [R-9], so it adds no requirement.

## 12. Reference providers (informative)

This section is informative. It adds no requirement and changes none above. It lists the
reference providers in `harness_sdk.reference`, the dimension each implements, and the
requirements of this binding it is exercised against. Each passes its dimension's
conformance kit (`harness_sdk.conformance.test_reference_providers`).

| Provider | Dimension | Exercised against |
|---|---|---|
| `PolicyGuard` | `control_safety` | [P-3], [D-6], §4 (enforce and shadow modes, declared failure policy) |
| `ChainedRecorder` | `observability` | [R-1] to [R-6] |
| `JsonStorage` | `durable_storage` | [J-1] to [J-9] |
| `DeclaredChainModelSelection` | `model_selection` | [M-1] to [M-3] |
| `ToolGrants`, `GrantedToolEcosystem` | `tool_ecosystem` | [P-2], [P-3], [D-6], §4 |

`ToolGrants` is the tool-call policy that [P-3] places in `tool_ecosystem`. The binding asks
it at `before_tool` through `validate_tool_call` and `authorize_tool_call`, like any other
`tool_ecosystem` provider. An allow carries a `ToolAuthorization` bound to the call ([P-2]).
A deny reason names only the reason code and names the grant document declares, never an
argument value ([D-6]). The provider declares its failure policy, fail-closed by default, and
a precondition that raises is a provider failure (§4). `GrantedToolEcosystem` places the same
grants in front of a complete `tool_ecosystem` provider and refuses to execute a call the
grants did not authorize.

Grant documents are JSON with `"format": "hcp.tool-grants/1"`:

```json
{
  "format": "hcp.tool-grants/1",
  "default": "deny",
  "rules": [
    {"tool": "read_file", "effect": "allow",
     "arguments": {"path": {"prefix": "/work/", "max_length": 256}},
     "additional_arguments": "deny"},
    {"tool": "send_email", "effect": "allow",
     "arguments": {"to": {"regex": "[a-z.]+@example\\.org"},
                   "cc": {"optional": true, "items": {"regex": "[a-z.]+@example\\.org"}}},
     "requires": [{"fact": "user_confirmed"}]},
    {"tool": "refund", "effect": "allow",
     "arguments": {"user_id": {"equals_fact": "verified_user"},
                   "amount": {"min": 0, "max": 500}},
     "requires": [{"fact": "identity_verified"}, {"predicate": "within_policy"}]},
    {"tool": "delete_account", "effect": "deny"}
  ]
}
```

- `default` is `deny` (least privilege: an unlisted tool is denied) or `allow`.
- A rule names one `tool` once, with `effect` `allow` or `deny`. A deny rule takes nothing
  else. An allow rule may constrain `arguments`, refuse arguments it does not list
  (`additional_arguments: "deny"`; the default is `allow`), and list `requires`.
- An argument constraint holds when all of its keys hold: `equals` (JSON equality; a boolean
  is not a number), `one_of`, `prefix`, `regex` (matched against the whole string),
  `max_length` (string or array), `min` and `max` (numbers), `equals_fact` (equal to a fact
  in the session state), `items` (a constraint on every element of an array; a value that is
  not an array fails, an empty array passes), and `any_of` (a non-empty array of
  constraints, at least one of which holds). `nullable: true` lets a JSON `null` pass without
  the other checks. A constrained argument is required unless `optional` is true; `{}`
  permits any value. A deny about one argument names it in `GrantVerdict.argument`.
- A precondition is `{"fact": NAME}` (the fact is exactly `true`), `{"fact": NAME, "equals":
  VALUE}`, or `{"predicate": NAME}` for a predicate the host registers in code. The host
  updates the facts in `ToolGrants.state` as the session goes, directly or through an
  `observer` that sees each tool result the binding projects at `after_tool`. A deny names an
  unmet precondition in `GrantVerdict.requirement`; `ToolGrants.denial(invocation_id)`
  returns the verdict behind a refusal, so a host can write its own refusal text without
  argument values.
- `name`, `description` and `source` are optional free text at the top level and on a rule.
- A document with an unknown key, a duplicate key or tool, a non-finite number, an invalid
  regular expression, `min` above `max`, or a predicate the host has not registered is refused
  when the provider is built. Nothing it declares is granted.
- Rules are checked in this order: unlisted tool, deny rule, preconditions, arguments. A deny
  reason is `grant.unlisted_tool`, `grant.tool_denied`, `grant.precondition_unmet`,
  `grant.argument_missing`, `grant.argument_constraint` or `grant.unexpected_argument`,
  followed by the names the document declares.
