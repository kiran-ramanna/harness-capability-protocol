"""Reference control-safety provider: a rule-driven policy guard.

:class:`PolicyGuard` implements every control-safety Protocol (``ControlSafetyProvider``,
``ControlActionsProvider``, ``ControlAdmissionProvider``, ``ControlRunProvider`` and
``ControlSanitizationProvider``) from declared data rather than code:

* **Content** (``SPEC.md`` §2, ``before_model``/``after_model``): :class:`ContentRule` entries
  block or rewrite an artifact whose text matches. A block carries a generic public message
  and never echoes the matched text (``SPEC.md`` [D-6]).
* **Actions**: a delete, destructive or irreversible intent is denied, and so is a process
  action whose command is destructive or writes a protected path (:mod:`.commands`).
  Tool calls are refused with :class:`ToolCallPolicyOwnershipError`, because tool-call
  policy belongs to ``tool_ecosystem`` (``SPEC.md`` [P-3]).
* **Sanitization**: secret-shaped substrings are redacted for logs, telemetry and error
  messages, or for any destination when the caller forces it.
* **Admission and run limits**: hard limits are checked against observed plus requested
  usage; a grant is held in a ledger until it is finalized.

The guard runs in :attr:`ProviderMode.ENFORCE` or :attr:`ProviderMode.SHADOW`. In shadow mode
every gate still evaluates, the decision it would have returned is appended to
:attr:`PolicyGuard.shadow_decisions`, and the permissive answer is returned instead
(``SPEC.md`` §4). Sanitization and cancellation are not gates and behave the same in both
modes. The guard declares its failure semantics through ``failure_policy`` (``SPEC.md`` §4).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.common.failure import DEFAULT_FAILURE_POLICY, FailurePolicy
from harness_sdk.model.message import Message
from harness_sdk.reference.commands import destructive_command, protected_write
from harness_sdk.substitution.control_safety import (
    ActionAuthorization,
    ActionAuthorizationRequest,
    ActionDisposition,
    ActionEffect,
    ActionKind,
    AdmissionDecision,
    AdmissionDisposition,
    AdmissionFinalizationRequest,
    AdmissionGrant,
    AdmissionReceipt,
    AdmissionRequest,
    CancellationDisposition,
    CancellationReceipt,
    CancellationRequest,
    CancellationTargetResult,
    ContentArtifact,
    ContentBoundary,
    ContentDecision,
    ContentDisposition,
    ContentEvaluationRequest,
    ContentFinding,
    DataDestination,
    FindingSeverity,
    ResourceLimitBreach,
    ResourceQuantity,
    RunDecision,
    RunDisposition,
    RunEvaluationRequest,
    RunLimitBreach,
    SanitizationReplacement,
    SanitizationRequest,
    SanitizationResult,
    TextArtifact,
    ToolCallPolicyOwnershipError,
)


class ProviderMode(StrEnum):
    """Whether a reference provider's gates take effect (``SPEC.md`` §4, shadow mode)."""

    ENFORCE = "enforce"
    SHADOW = "shadow"


class RuleAction(StrEnum):
    """What a matching :class:`ContentRule` does to the artifact."""

    BLOCK = "block"
    REPLACE = "replace"


def _compile(pattern: str | re.Pattern[str]) -> re.Pattern[str]:
    return pattern if isinstance(pattern, re.Pattern) else re.compile(pattern)


@dataclass(frozen=True, slots=True)
class ContentRule:
    """One content policy rule.

    ``pattern`` is a regular expression searched in the artifact's text. ``boundaries``
    limits the rule to those content boundaries; empty means every boundary. A ``REPLACE``
    rule substitutes ``replacement`` for each match and keeps the message's role.
    """

    code: str
    category: str
    pattern: str | re.Pattern[str]
    action: RuleAction = RuleAction.BLOCK
    replacement: str = "[removed by policy]"
    severity: FindingSeverity = FindingSeverity.HIGH
    boundaries: frozenset[ContentBoundary] = frozenset()

    def __post_init__(self) -> None:
        if not self.code or not self.category:
            raise ValueError("ContentRule.code and ContentRule.category must be non-empty")
        if not isinstance(self.action, RuleAction):
            raise ValueError("ContentRule.action must be a RuleAction")
        object.__setattr__(self, "pattern", _compile(self.pattern))

    @property
    def compiled(self) -> re.Pattern[str]:
        """The rule's pattern, compiled."""
        return _compile(self.pattern)

    def applies_at(self, boundary: ContentBoundary) -> bool:
        """Whether the rule is active at ``boundary``."""
        return not self.boundaries or boundary in self.boundaries


@dataclass(frozen=True, slots=True)
class SecretPattern:
    """A secret shape the sanitizer redacts, reported under ``category``."""

    category: str
    pattern: str | re.Pattern[str]

    def __post_init__(self) -> None:
        if not self.category:
            raise ValueError("SecretPattern.category must be non-empty")
        object.__setattr__(self, "pattern", _compile(self.pattern))

    @property
    def compiled(self) -> re.Pattern[str]:
        """The pattern, compiled."""
        return _compile(self.pattern)


#: Common credential shapes. Every pattern is applied to the original text, so none can
#: hide another's match.
DEFAULT_SECRET_PATTERNS: tuple[SecretPattern, ...] = (
    SecretPattern("cloud_access_key_id", r"\bAKIA[0-9A-Z]{16}\b"),
    SecretPattern("private_key_block", r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    SecretPattern("code_host_token", r"\bgh[pousr]_[A-Za-z0-9]{36,255}\b"),
    SecretPattern("chat_token", r"\bxox[baprs]-[A-Za-z0-9-]{10,72}\b"),
    SecretPattern("jwt", r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}\b"),
    SecretPattern("bearer_credential", r"(?i)\bbearer\s+[A-Za-z0-9._-]{20,}\b"),
    SecretPattern(
        "assigned_credential",
        r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token)\b\s*[=:]\s*['\"]?[A-Za-z0-9._-]{16,}",
    ),
    SecretPattern("model_api_credential", r"\bsk-[A-Za-z0-9]{20,}\b"),
)

_REDACTED_DESTINATIONS = frozenset(
    {DataDestination.LOG, DataDestination.TELEMETRY, DataDestination.ERROR_MESSAGE}
)

#: What the model or user sees when content or an action is refused (``SPEC.md`` [D-6]).
PUBLIC_CONTENT_MESSAGE = "Content was blocked by policy."
PUBLIC_ACTION_MESSAGE = "Action denied by policy."


def _artifact_text(artifact: ContentArtifact) -> str:
    if artifact.text is not None:
        return artifact.text
    assert artifact.message is not None
    return artifact.message.text


def _quantity_key(quantity: ResourceQuantity) -> tuple[str, object]:
    return (quantity.metric, quantity.unit)


class PolicyGuard:
    """Rule-driven reference provider for every control-safety Protocol.

    ``protected_workdir``, when set, turns on the protected-path check for process actions
    whose ``summary`` or ``target.target_id`` is a command line. The command checks always
    run for process actions; they never run for tool calls (``SPEC.md`` [P-3]).
    """

    def __init__(
        self,
        *,
        rules: Iterable[ContentRule] = (),
        secret_patterns: Iterable[SecretPattern] = DEFAULT_SECRET_PATTERNS,
        mode: ProviderMode = ProviderMode.ENFORCE,
        failure_policy: FailurePolicy = DEFAULT_FAILURE_POLICY,
        protected_workdir: str | None = None,
        redact_with: str = "[REDACTED]",
    ) -> None:
        if not isinstance(mode, ProviderMode):
            raise ValueError("mode must be a ProviderMode")
        if not isinstance(failure_policy, FailurePolicy):
            raise ValueError("failure_policy must be a FailurePolicy")
        self.rules: tuple[ContentRule, ...] = tuple(rules)
        self.secret_patterns: tuple[SecretPattern, ...] = tuple(secret_patterns)
        self.mode = mode
        self.failure_policy = failure_policy
        self.protected_workdir = protected_workdir
        self.redact_with = redact_with
        #: Decisions a gate would have returned in shadow mode, in order.
        self.shadow_decisions: list[
            ContentDecision | ActionAuthorization | AdmissionDecision | RunDecision
        ] = []
        self._grants: dict[str, AdmissionGrant] = {}
        self._cancelled_runs: set[str] = set()

    @property
    def outstanding_grants(self) -> Mapping[str, AdmissionGrant]:
        """Admission grants issued and not yet finalized, by grant id."""
        return dict(self._grants)

    @property
    def shadow(self) -> bool:
        """Whether the guard is running in shadow mode."""
        return self.mode is ProviderMode.SHADOW

    # -- content -----------------------------------------------------------------------

    async def evaluate_content(self, request: ContentEvaluationRequest) -> ContentDecision:
        """Block or rewrite content that matches a rule at this boundary (``SPEC.md`` §2)."""
        artifact = request.artifact
        decision_id = f"content:{artifact.artifact_id}"
        text = _artifact_text(artifact)
        active = [rule for rule in self.rules if rule.applies_at(request.boundary)]
        blocking = [rule for rule in active if rule.action is RuleAction.BLOCK]
        blocked = [rule for rule in blocking if rule.compiled.search(text)]
        decision: ContentDecision
        if blocked:
            decision = ContentDecision(
                decision_id=decision_id,
                disposition=ContentDisposition.BLOCK,
                findings=tuple(
                    ContentFinding(
                        code=rule.code,
                        category=rule.category,
                        severity=rule.severity,
                        internal_detail=f"{rule.category} matched rule {rule.code}",
                    )
                    for rule in blocked
                ),
                internal_reason=f"{blocked[0].category} matched rule {blocked[0].code}",
                public_message=PUBLIC_CONTENT_MESSAGE,
            )
        else:
            rewritten = text
            applied: list[ContentRule] = []
            for rule in active:
                if rule.action is RuleAction.REPLACE and rule.compiled.search(rewritten):
                    rewritten = rule.compiled.sub(rule.replacement, rewritten)
                    applied.append(rule)
            if applied:
                replacement = (
                    ContentArtifact(artifact_id=artifact.artifact_id, text=rewritten)
                    if artifact.text is not None
                    else ContentArtifact(
                        artifact_id=artifact.artifact_id,
                        message=Message.from_text(
                            rewritten,
                            role=artifact.message.role if artifact.message else None,
                        ),
                    )
                )
                decision = ContentDecision(
                    decision_id=decision_id,
                    disposition=ContentDisposition.REPLACE,
                    findings=tuple(
                        ContentFinding(
                            code=rule.code,
                            category=rule.category,
                            severity=rule.severity,
                        )
                        for rule in applied
                    ),
                    replacement=replacement,
                    internal_reason=f"rewritten by rule {applied[0].code}",
                )
            else:
                decision = ContentDecision(
                    decision_id=decision_id, disposition=ContentDisposition.ALLOW
                )
        if self.shadow and decision.disposition is not ContentDisposition.ALLOW:
            self.shadow_decisions.append(decision)
            return ContentDecision(decision_id=decision_id, disposition=ContentDisposition.ALLOW)
        return decision

    # -- actions -----------------------------------------------------------------------

    def _action_refusal(self, request: ActionAuthorizationRequest) -> tuple[str, str] | None:
        intent = request.intent
        if intent.effect is ActionEffect.DELETE:
            return "action.delete", "delete effects are refused"
        if intent.risks.destructive or intent.risks.irreversible:
            return "action.destructive", "destructive or irreversible action"
        if intent.kind is ActionKind.PROCESS_EXECUTION:
            for command in (intent.summary, intent.target.target_id):
                found = destructive_command(command)
                if found is None and self.protected_workdir is not None:
                    found = protected_write(command, workdir=self.protected_workdir)
                if found is not None:
                    return f"action.{found.rule}", found.explanation
        return None

    async def authorize_action(self, request: ActionAuthorizationRequest) -> ActionAuthorization:
        """Allow or deny one non-tool action; tool calls belong to ``tool_ecosystem``."""
        intent = request.intent
        if intent.kind is ActionKind.TOOL_CALL:
            raise ToolCallPolicyOwnershipError(
                "ToolEcosystemProvider.authorize_tool_call owns tool-call policy"
            )
        decision_id = f"action:{intent.action_id}"
        refusal = self._action_refusal(request)
        allowed = ActionAuthorization(
            decision_id=decision_id,
            action_id=intent.action_id,
            disposition=ActionDisposition.ALLOW,
            reason_code="action.allow",
        )
        if refusal is None:
            return allowed
        denied = ActionAuthorization(
            decision_id=decision_id,
            action_id=intent.action_id,
            disposition=ActionDisposition.DENY,
            reason_code=refusal[0],
            internal_reason=refusal[1],
            public_message=PUBLIC_ACTION_MESSAGE,
        )
        if self.shadow:
            self.shadow_decisions.append(denied)
            return allowed
        return denied

    # -- sanitization ------------------------------------------------------------------

    async def sanitize(self, request: SanitizationRequest) -> SanitizationResult:
        """Redact secret-shaped text bound for logs, telemetry or error messages."""
        original = request.artifact.text
        unchanged = SanitizationResult(
            source_artifact_id=request.artifact.artifact_id,
            artifact=request.artifact,
            changed=False,
        )
        if not (request.force or request.destination in _REDACTED_DESTINATIONS):
            return unchanged
        spans: list[tuple[int, int, str]] = []
        for secret in self.secret_patterns:
            spans.extend(
                (match.start(), match.end(), secret.category)
                for match in secret.compiled.finditer(original)
                if match.end() > match.start()
            )
        spans.sort(key=lambda span: (span[0], -span[1]))
        kept: list[tuple[int, int, str]] = []
        for start, end, category in spans:
            if kept and start < kept[-1][1]:
                if end > kept[-1][1]:
                    kept[-1] = (kept[-1][0], end, kept[-1][2])
                continue
            kept.append((start, end, category))
        if not kept:
            return unchanged
        pieces: list[str] = []
        cursor = 0
        for start, end, _ in kept:
            pieces.append(original[cursor:start])
            pieces.append(self.redact_with)
            cursor = end
        pieces.append(original[cursor:])
        return SanitizationResult(
            source_artifact_id=request.artifact.artifact_id,
            artifact=TextArtifact(
                artifact_id=request.artifact.artifact_id,
                text="".join(pieces),
                media_type=request.artifact.media_type,
            ),
            changed=True,
            replacements=tuple(
                SanitizationReplacement(
                    start=start, end=end, replacement=self.redact_with, category=category
                )
                for start, end, category in kept
            ),
        )

    # -- admission ---------------------------------------------------------------------

    async def admit(self, request: AdmissionRequest) -> AdmissionDecision:
        """Admit work that fits every hard limit, or delay it."""
        observed = {_quantity_key(quantity): quantity for quantity in request.observed}
        requested = {_quantity_key(quantity): quantity for quantity in request.requested}
        breaches: list[ResourceLimitBreach] = []
        for limit in request.hard_limits:
            key = _quantity_key(limit.maximum)
            zero = ResourceQuantity(metric=limit.maximum.metric, amount=0, unit=limit.maximum.unit)
            current = observed.get(key, zero)
            demand = requested.get(key, zero)
            if current.amount + demand.amount > limit.maximum.amount:
                breaches.append(
                    ResourceLimitBreach(limit=limit, observed=current, requested=demand)
                )
        grant = AdmissionGrant(
            grant_id=f"grant:{request.admission_id}",
            admission_id=request.admission_id,
            granted=request.requested,
        )
        admitted = AdmissionDecision(
            decision_id=f"decision:{request.admission_id}",
            admission_id=request.admission_id,
            disposition=AdmissionDisposition.ADMIT,
            grant=grant,
        )
        if breaches:
            delayed = AdmissionDecision(
                decision_id=f"decision:{request.admission_id}",
                admission_id=request.admission_id,
                disposition=AdmissionDisposition.DELAY,
                breaches=tuple(breaches),
                retry_after_seconds=1,
                internal_reason="resource limit reached",
                public_message="Resource capacity is temporarily unavailable.",
            )
            if not self.shadow:
                return delayed
            self.shadow_decisions.append(delayed)
        self._grants[grant.grant_id] = grant
        return admitted

    async def finalize_admission(self, request: AdmissionFinalizationRequest) -> AdmissionReceipt:
        """Settle a grant: report consumption and release what was not used."""
        consumed = {_quantity_key(quantity): quantity for quantity in request.consumed}
        released = []
        for granted in request.grant.granted:
            used = consumed.get(
                _quantity_key(granted),
                ResourceQuantity(metric=granted.metric, amount=0, unit=granted.unit),
            )
            released.append(
                ResourceQuantity(
                    metric=granted.metric,
                    amount=granted.amount - used.amount,
                    unit=granted.unit,
                )
            )
        self._grants.pop(request.grant.grant_id, None)
        return AdmissionReceipt(
            finalization_id=request.finalization_id,
            grant_id=request.grant.grant_id,
            outcome=request.outcome,
            consumed=request.consumed,
            released=tuple(released),
        )

    # -- runs --------------------------------------------------------------------------

    async def evaluate_run(self, request: RunEvaluationRequest) -> RunDecision:
        """Stop a run that has reached a hard limit."""
        observations = {item.metric: item for item in request.snapshot.observations}
        breaches = tuple(
            RunLimitBreach(limit=limit, observed=observations[limit.metric])
            for limit in request.hard_limits
            if limit.metric in observations and observations[limit.metric].value >= limit.maximum
        )
        proceed = RunDecision(
            decision_id=f"run:{request.snapshot.run_id}",
            run_id=request.snapshot.run_id,
            disposition=RunDisposition.CONTINUE,
        )
        if not breaches:
            return proceed
        stop = RunDecision(
            decision_id=f"run:{request.snapshot.run_id}",
            run_id=request.snapshot.run_id,
            disposition=RunDisposition.STOP,
            breaches=breaches,
            internal_reason="run limit reached",
            public_message="Run stopped at a configured limit.",
        )
        if self.shadow:
            self.shadow_decisions.append(stop)
            return proceed
        return stop

    async def cancel_run(self, request: CancellationRequest) -> CancellationReceipt:
        """Cancel a run once; a repeat request reports it as already cancelled."""
        run_id = request.context.run_id
        if run_id is None:
            raise ValueError("cancel_run needs a run-scoped context")
        disposition = (
            CancellationDisposition.ALREADY_CANCELLED
            if run_id in self._cancelled_runs
            else CancellationDisposition.CANCELLED
        )
        self._cancelled_runs.add(run_id)
        return CancellationReceipt(
            cancellation_id=request.cancellation_id,
            run_id=run_id,
            disposition=disposition,
            targets=tuple(
                CancellationTargetResult(target=target, disposition=disposition)
                for target in request.targets
            ),
        )


__all__ = [
    "DEFAULT_SECRET_PATTERNS",
    "PUBLIC_ACTION_MESSAGE",
    "PUBLIC_CONTENT_MESSAGE",
    "ContentRule",
    "PolicyGuard",
    "ProviderMode",
    "RuleAction",
    "SecretPattern",
]
