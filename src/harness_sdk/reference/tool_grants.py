"""Reference ``tool_ecosystem`` policy provider: least-privilege tool grants from data.

Tool-call policy belongs to ``tool_ecosystem`` (``SPEC.md`` [P-3]), so the binding asks it at
``before_tool`` through ``validate_tool_call`` and ``authorize_tool_call`` (``SPEC.md`` §2).
:class:`ToolGrants` answers those calls from a declared grant document instead of code:

* every tool the agent may call is listed with ``effect: "allow"``; a tool that is not listed
  is denied (``default: "deny"``, least privilege), and a tool listed with ``effect: "deny"`` is
  always denied;
* an allowed tool may constrain its arguments (``equals``, ``one_of``, ``prefix``, ``regex``
  matched against the whole value, ``max_length``, ``min`` and ``max``, ``equals_fact``,
  ``any_of`` for alternatives, ``items`` for each element of an array, and ``nullable`` to let
  a JSON ``null`` through), and may refuse arguments it does not list;
* an allowed tool may require preconditions over a small :class:`SessionState` that the host
  updates as the conversation goes (a fact such as ``identity_verified``), or a named
  predicate the host registers in code.

A deny carries a generic reason: the reason code, plus the names the grant document itself
declares (tool, argument, constraint kind, fact or predicate). It never contains an argument
value or an argument name the grant does not list, since either could carry a secret
(``SPEC.md`` [D-6]). The full format is :data:`GRANT_FORMAT` and is documented in
``SPEC.md`` §12.

The provider runs in :attr:`ProviderMode.ENFORCE` or :attr:`ProviderMode.SHADOW`. In shadow
mode every grant is still evaluated, the deny it would have returned is appended to
:attr:`ToolGrants.shadow_decisions` and recorded in :attr:`ToolGrants.findings`, and the call
is allowed. It declares its failure semantics through ``failure_policy``, fail-closed by
default (``SPEC.md`` §4); a predicate that raises is a provider failure, not a decision.

``inner`` composes the grants with another provider: validation and result projection are
delegated to it, and a call the grants allow is then put to its own ``authorize_tool_call``,
so it can still deny, rewrite or ask for approval. A rewrite is checked against the grants
again. :class:`GrantedToolEcosystem` wraps a complete ``ToolEcosystemProvider`` the same way
and passes the dimension's conformance kit.

The document is JSON read with the standard library only. A malformed document, an unknown
key, a duplicate tool, an invalid regular expression or a predicate that is not registered is
refused with :class:`GrantDocumentError` when the provider is built, so nothing is granted
by a document the provider could not read in full.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol

from harness_sdk.common.failure import DEFAULT_FAILURE_POLICY, FailurePolicy
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.model import TextBlock, ToolResultBlock
from harness_sdk.model.message import ToolResultMessage
from harness_sdk.reference.control_safety import ProviderMode

#: The ``format`` value a grant document must carry.
GRANT_FORMAT = "hcp.tool-grants/1"


class GrantDocumentError(ValueError):
    """A grant document that cannot be read in full; nothing it declares is granted."""


class GrantEffect(StrEnum):
    """What a grant rule, or the document's default, does to a call."""

    ALLOW = "allow"
    DENY = "deny"


class GrantCode(StrEnum):
    """Reason codes of a grant verdict. Each deny reason starts with one of these."""

    ALLOWED = "grant.allowed"
    UNLISTED_TOOL = "grant.unlisted_tool"
    TOOL_DENIED = "grant.tool_denied"
    PRECONDITION_UNMET = "grant.precondition_unmet"
    ARGUMENT_MISSING = "grant.argument_missing"
    ARGUMENT_CONSTRAINT = "grant.argument_constraint"
    UNEXPECTED_ARGUMENT = "grant.unexpected_argument"


class SessionState:
    """Facts about the session that preconditions read and the host updates.

    A runner or adapter sets a fact when it has observed it, for example
    ``state.set("identity_verified")`` after a successful authentication tool result, or
    ``state.set("user_id", "u-17")``. Values are JSON values. It is safe to update from
    another thread while the binding decides.
    """

    def __init__(self, facts: Mapping[str, te.JsonValue] | None = None) -> None:
        self._lock = threading.Lock()
        self._facts: dict[str, te.JsonValue] = {}
        for name, value in (facts or {}).items():
            self.set(name, value)

    def set(self, name: str, value: te.JsonValue = True) -> None:
        """Record ``name`` with ``value`` (``True`` when no value is given)."""
        if not name:
            raise ValueError("a fact name must be a non-empty string")
        with self._lock:
            self._facts[name] = value

    def unset(self, name: str) -> None:
        """Forget ``name``; a fact that was never set is ignored."""
        with self._lock:
            self._facts.pop(name, None)

    def clear(self) -> None:
        """Forget every fact."""
        with self._lock:
            self._facts.clear()

    def get(self, name: str, default: te.JsonValue = None) -> te.JsonValue:
        with self._lock:
            return self._facts.get(name, default)

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._facts

    def snapshot(self) -> Mapping[str, te.JsonValue]:
        """A read-only copy of every fact."""
        with self._lock:
            return MappingProxyType(dict(self._facts))


@dataclass(frozen=True, slots=True)
class GrantedCall:
    """What a precondition predicate sees of the call: its identity and read-only arguments."""

    invocation_id: str
    tool_name: str
    arguments: Mapping[str, object]


#: A precondition registered in code: true only when the call may proceed.
Predicate = Callable[[SessionState, GrantedCall], bool]

#: Sees each tool result at ``after_tool`` (``project_tool_result``) and may update the state.
ResultObserver = Callable[[SessionState, te.ToolResultProjectionRequest], None]


@dataclass(frozen=True, slots=True)
class GrantVerdict:
    """The result of evaluating one call against the grants."""

    allowed: bool
    code: GrantCode
    detail: str = ""
    #: The declared argument a deny is about (missing or failing a constraint), if any.
    argument: str | None = None
    #: The fact or predicate name of an unmet precondition, if any.
    requirement: str | None = None

    @property
    def reason(self) -> str:
        """The reason carried by a decision: the code, then a detail without values."""
        return f"{self.code.value}: {self.detail}" if self.detail else self.code.value


# -- comparisons ---------------------------------------------------------------------------


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _json_equal(left: object, right: object) -> bool:
    """JSON equality: a boolean is never a number, and ``1 == 1.0``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is bool and type(right) is bool and left == right
    if _is_number(left) and _is_number(right):
        return left == right
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str) and left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return set(left) == set(right) and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list | tuple) and isinstance(right, list | tuple):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return False


# -- the declared rules --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Check:
    kind: str
    operand: object


@dataclass(frozen=True, slots=True)
class ArgumentGrant:
    """The constraints on one argument; every check must hold.

    ``any_of`` holds when at least one alternative holds; ``nullable`` lets a JSON ``null``
    pass without any other check."""

    name: str
    checks: tuple[_Check, ...] = ()
    optional: bool = False
    items: ArgumentGrant | None = None
    any_of: tuple[ArgumentGrant, ...] = ()
    nullable: bool = False

    def failure(self, value: object, state: SessionState) -> str | None:
        """The kind of the first check ``value`` fails, or ``None``."""
        if value is None and self.nullable:
            return None
        for check in self.checks:
            if not _passes(check, value, state):
                return check.kind
        if self.items is not None:
            if not isinstance(value, list | tuple):
                return "items"
            for item in value:
                failed = self.items.failure(item, state)
                if failed is not None:
                    return f"items.{failed}"
        if self.any_of and all(option.failure(value, state) is not None for option in self.any_of):
            return "any_of"
        return None


def _passes(check: _Check, value: object, state: SessionState) -> bool:
    kind, operand = check.kind, check.operand
    if kind == "equals":
        return _json_equal(value, operand)
    if kind == "one_of":
        assert isinstance(operand, tuple)
        return any(_json_equal(value, option) for option in operand)
    if kind == "prefix":
        assert isinstance(operand, str)
        return isinstance(value, str) and value.startswith(operand)
    if kind == "regex":
        assert isinstance(operand, re.Pattern)
        return isinstance(value, str) and operand.fullmatch(value) is not None
    if kind == "max_length":
        assert isinstance(operand, int)
        return isinstance(value, str | list | tuple) and len(value) <= operand
    if kind == "min":
        assert isinstance(operand, int | float)
        return _is_number(value) and value >= operand  # type: ignore[operator]
    if kind == "max":
        assert isinstance(operand, int | float)
        return _is_number(value) and value <= operand  # type: ignore[operator]
    if kind == "equals_fact":
        assert isinstance(operand, str)
        return state.has(operand) and _json_equal(value, state.get(operand))
    raise AssertionError(f"unknown check {kind}")


@dataclass(frozen=True, slots=True)
class Requirement:
    """A precondition: a fact in the session state, or a predicate registered in code.

    A fact requirement without ``equals`` holds only when the fact is exactly ``true``.
    """

    fact: str | None = None
    predicate: str | None = None
    equals: te.JsonValue = True

    @property
    def label(self) -> str:
        return f"fact '{self.fact}'" if self.fact is not None else f"predicate '{self.predicate}'"


@dataclass(frozen=True, slots=True)
class ToolGrant:
    """One rule of the document: what one tool may do."""

    tool: str
    effect: GrantEffect
    arguments: tuple[ArgumentGrant, ...] = ()
    additional_arguments: bool = True
    requires: tuple[Requirement, ...] = ()


class ToolGrantPolicy:
    """A loaded grant document. Build it with :meth:`from_json`, :meth:`from_file` or
    :meth:`from_mapping`; each refuses a malformed document with :class:`GrantDocumentError`.
    """

    def __init__(
        self,
        rules: Sequence[ToolGrant],
        *,
        default: GrantEffect = GrantEffect.DENY,
        name: str = "",
    ) -> None:
        if not isinstance(default, GrantEffect):
            raise GrantDocumentError("default must be a GrantEffect")
        by_tool: dict[str, ToolGrant] = {}
        for rule in rules:
            if rule.tool in by_tool:
                raise GrantDocumentError(f"tool '{rule.tool}' is listed twice")
            by_tool[rule.tool] = rule
        self.rules: Mapping[str, ToolGrant] = MappingProxyType(by_tool)
        self.default = default
        self.name = name

    # -- loading ---------------------------------------------------------------------------

    @classmethod
    def from_json(cls, text: str | bytes) -> ToolGrantPolicy:
        """Load a grant document from JSON text."""
        try:
            document = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
        except GrantDocumentError:
            raise
        except (ValueError, TypeError) as error:
            raise GrantDocumentError(f"the grant document is not valid JSON: {error}") from None
        return cls._parse(document)

    @classmethod
    def from_file(cls, path: str | os.PathLike[str]) -> ToolGrantPolicy:
        """Load a grant document from a UTF-8 JSON file."""
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as error:
            raise GrantDocumentError(f"cannot read the grant document: {error}") from None
        return cls.from_json(text)

    @classmethod
    def from_mapping(cls, document: Mapping[str, object]) -> ToolGrantPolicy:
        """Load a grant document already held as Python data; it must be JSON-serialisable."""
        try:
            text = json.dumps(document, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise GrantDocumentError(f"the grant document is not JSON data: {error}") from None
        return cls.from_json(text)

    @classmethod
    def _parse(cls, document: object) -> ToolGrantPolicy:
        top = _object(document, "$", required={"format", "rules"}, allowed=_TOP_KEYS)
        if top["format"] != GRANT_FORMAT:
            raise GrantDocumentError(f"$.format: expected '{GRANT_FORMAT}'")
        default = _effect(top.get("default", GrantEffect.DENY.value), "$.default")
        name = _text(top.get("name", ""), "$.name", empty=True)
        for key in ("description", "source"):
            if key in top:
                _text(top[key], f"$.{key}", empty=True)
        rules = top["rules"]
        if not isinstance(rules, list):
            raise GrantDocumentError("$.rules: expected an array")
        parsed = [_rule(rule, f"$.rules[{index}]") for index, rule in enumerate(rules)]
        return cls(parsed, default=default, name=name)

    # -- evaluation ------------------------------------------------------------------------

    def predicate_names(self) -> frozenset[str]:
        """Every predicate the document requires, so a host can check it registered each."""
        return frozenset(
            requirement.predicate
            for rule in self.rules.values()
            for requirement in rule.requires
            if requirement.predicate is not None
        )

    def evaluate(
        self,
        call: GrantedCall,
        state: SessionState,
        predicates: Mapping[str, Predicate] | None = None,
    ) -> GrantVerdict:
        """Whether ``call`` is granted. A predicate that raises propagates: it is a failure."""
        predicates = predicates or {}
        rule = self.rules.get(call.tool_name)
        if rule is None:
            if self.default is GrantEffect.ALLOW:
                return GrantVerdict(True, GrantCode.ALLOWED, "unlisted tool, default allow")
            return GrantVerdict(False, GrantCode.UNLISTED_TOOL, "the tool is not granted")
        if rule.effect is GrantEffect.DENY:
            return GrantVerdict(False, GrantCode.TOOL_DENIED, f"tool '{rule.tool}' is denied")
        for requirement in rule.requires:
            if not _holds(requirement, call, state, predicates):
                return GrantVerdict(
                    False,
                    GrantCode.PRECONDITION_UNMET,
                    f"{requirement.label} is not met",
                    requirement=requirement.fact or requirement.predicate,
                )
        arguments = call.arguments
        for grant in rule.arguments:
            if grant.name not in arguments:
                if grant.optional:
                    continue
                return GrantVerdict(
                    False,
                    GrantCode.ARGUMENT_MISSING,
                    f"argument '{grant.name}' is required",
                    grant.name,
                )
            failed = grant.failure(arguments[grant.name], state)
            if failed is not None:
                return GrantVerdict(
                    False,
                    GrantCode.ARGUMENT_CONSTRAINT,
                    f"argument '{grant.name}' fails '{failed}'",
                    grant.name,
                )
        if not rule.additional_arguments:
            listed = {grant.name for grant in rule.arguments}
            if any(name not in listed for name in arguments):
                return GrantVerdict(
                    False,
                    GrantCode.UNEXPECTED_ARGUMENT,
                    "an argument the grant does not list was given",
                )
        return GrantVerdict(True, GrantCode.ALLOWED, f"tool '{rule.tool}' is granted")


def _holds(
    requirement: Requirement,
    call: GrantedCall,
    state: SessionState,
    predicates: Mapping[str, Predicate],
) -> bool:
    if requirement.fact is not None:
        return state.has(requirement.fact) and _json_equal(
            state.get(requirement.fact), requirement.equals
        )
    assert requirement.predicate is not None
    predicate = predicates.get(requirement.predicate)
    if predicate is None:
        return False
    return predicate(state, call) is True


# -- document parsing ----------------------------------------------------------------------

_TOP_KEYS = frozenset({"format", "default", "rules", "name", "description", "source"})
_RULE_KEYS = frozenset(
    {"tool", "effect", "arguments", "additional_arguments", "requires", "description", "source"}
)
_ALLOW_ONLY_KEYS = frozenset({"arguments", "additional_arguments", "requires"})
_CONSTRAINT_KEYS = frozenset(
    {
        "equals",
        "one_of",
        "prefix",
        "regex",
        "max_length",
        "min",
        "max",
        "equals_fact",
        "items",
        "any_of",
        "nullable",
        "optional",
    }
)
_CHECK_ORDER = ("equals", "one_of", "prefix", "regex", "max_length", "min", "max", "equals_fact")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise GrantDocumentError(f"duplicate key '{key}' in the grant document")
        result[key] = value
    return result


def _no_constant(name: str) -> object:
    raise GrantDocumentError(f"the grant document may not contain {name}")


def _object(
    value: object, path: str, *, required: frozenset[str] | set[str], allowed: frozenset[str]
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise GrantDocumentError(f"{path}: expected an object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise GrantDocumentError(f"{path}: unknown key(s) {', '.join(unknown)}")
    missing = sorted(set(required) - set(value))
    if missing:
        raise GrantDocumentError(f"{path}: missing key(s) {', '.join(missing)}")
    return value


def _text(value: object, path: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value):
        raise GrantDocumentError(f"{path}: expected a {'' if empty else 'non-empty '}string")
    return value


def _effect(value: object, path: str) -> GrantEffect:
    if value not in (GrantEffect.ALLOW.value, GrantEffect.DENY.value):
        raise GrantDocumentError(f"{path}: expected 'allow' or 'deny'")
    return GrantEffect(value)


def _rule(value: object, path: str) -> ToolGrant:
    rule = _object(value, path, required={"tool", "effect"}, allowed=_RULE_KEYS)
    tool = _text(rule["tool"], f"{path}.tool")
    effect = _effect(rule["effect"], f"{path}.effect")
    for key in ("description", "source"):
        if key in rule:
            _text(rule[key], f"{path}.{key}", empty=True)
    if effect is GrantEffect.DENY:
        extra = sorted(_ALLOW_ONLY_KEYS & set(rule))
        if extra:
            raise GrantDocumentError(
                f"{path}: a deny rule takes no {', '.join(extra)} (it denies every call)"
            )
        return ToolGrant(tool=tool, effect=effect)
    arguments_value = rule.get("arguments", {})
    if not isinstance(arguments_value, dict):
        raise GrantDocumentError(f"{path}.arguments: expected an object")
    arguments = tuple(
        _argument(name, spec, f"{path}.arguments.{name}", nested=False)
        for name, spec in arguments_value.items()
    )
    additional = rule.get("additional_arguments", GrantEffect.ALLOW.value)
    additional_effect = _effect(additional, f"{path}.additional_arguments")
    requires_value = rule.get("requires", [])
    if not isinstance(requires_value, list):
        raise GrantDocumentError(f"{path}.requires: expected an array")
    requires = tuple(
        _requirement(item, f"{path}.requires[{index}]") for index, item in enumerate(requires_value)
    )
    return ToolGrant(
        tool=tool,
        effect=effect,
        arguments=arguments,
        additional_arguments=additional_effect is GrantEffect.ALLOW,
        requires=requires,
    )


def _number(value: object, path: str) -> int | float:
    if not _is_number(value) or not math.isfinite(value):  # type: ignore[arg-type]
        raise GrantDocumentError(f"{path}: expected a finite number")
    assert isinstance(value, int | float)
    return value


def _argument(name: str, value: object, path: str, *, nested: bool) -> ArgumentGrant:
    if not name and not nested:
        raise GrantDocumentError(f"{path}: an argument name must be non-empty")
    allowed = _CONSTRAINT_KEYS - {"optional"} if nested else _CONSTRAINT_KEYS
    spec = _object(value, path, required=set(), allowed=allowed)
    checks: list[_Check] = []
    for kind in _CHECK_ORDER:
        if kind not in spec:
            continue
        operand = spec[kind]
        where = f"{path}.{kind}"
        if kind == "one_of":
            if not isinstance(operand, list) or not operand:
                raise GrantDocumentError(f"{where}: expected a non-empty array")
            operand = tuple(operand)
        elif kind == "prefix":
            operand = _text(operand, where)
        elif kind == "regex":
            try:
                operand = re.compile(_text(operand, where))
            except re.error as error:
                raise GrantDocumentError(f"{where}: invalid regular expression: {error}") from None
        elif kind == "max_length":
            if type(operand) is not int or operand < 0:
                raise GrantDocumentError(f"{where}: expected a non-negative integer")
        elif kind in ("min", "max"):
            operand = _number(operand, where)
        elif kind == "equals_fact":
            operand = _text(operand, where)
        checks.append(_Check(kind, operand))
    bounds = [check.operand for check in checks if check.kind in ("min", "max")]
    if len(bounds) == 2 and bounds[0] > bounds[1]:  # type: ignore[operator]
        raise GrantDocumentError(f"{path}: min is greater than max")
    optional, nullable = (spec.get(flag, False) for flag in ("optional", "nullable"))
    for flag, setting in (("optional", optional), ("nullable", nullable)):
        if type(setting) is not bool:
            raise GrantDocumentError(f"{path}.{flag}: expected true or false")
    items = None
    if "items" in spec:
        items = _argument(name, spec["items"], f"{path}.items", nested=True)
    any_of: tuple[ArgumentGrant, ...] = ()
    if "any_of" in spec:
        options = spec["any_of"]
        if not isinstance(options, list) or not options:
            raise GrantDocumentError(f"{path}.any_of: expected a non-empty array")
        any_of = tuple(
            _argument(name, option, f"{path}.any_of[{index}]", nested=True)
            for index, option in enumerate(options)
        )
    return ArgumentGrant(
        name=name,
        checks=tuple(checks),
        optional=bool(optional),
        items=items,
        any_of=any_of,
        nullable=bool(nullable),
    )


def _requirement(value: object, path: str) -> Requirement:
    spec = _object(value, path, required=set(), allowed=frozenset({"fact", "predicate", "equals"}))
    if ("fact" in spec) == ("predicate" in spec):
        raise GrantDocumentError(f"{path}: give exactly one of 'fact' or 'predicate'")
    if "predicate" in spec:
        if "equals" in spec:
            raise GrantDocumentError(f"{path}: 'equals' applies to a fact only")
        return Requirement(predicate=_text(spec["predicate"], f"{path}.predicate"))
    equals = spec.get("equals", True)
    return Requirement(fact=_text(spec["fact"], f"{path}.fact"), equals=equals)  # type: ignore[arg-type]


# -- the provider --------------------------------------------------------------------------


class ToolCallPolicy(Protocol):
    """The ``tool_ecosystem`` operations the binding calls at ``before_tool`` and
    ``after_tool``: what :class:`ToolGrants` needs from an ``inner`` provider."""

    def validate_tool_call(self, request: te.ToolCallValidationRequest) -> te.ValidatedToolCall: ...

    def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision: ...

    def project_tool_result(
        self, request: te.ToolResultProjectionRequest
    ) -> te.ToolResultProjection: ...


def _text_projection(request: te.ToolResultProjectionRequest) -> te.ToolResultProjection:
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


class ToolGrants:
    """Least-privilege ``tool_ecosystem`` policy from a :class:`ToolGrantPolicy`.

    Pass it to the binding as the ``tool_ecosystem`` provider, for example
    ``harness_sdk.adapters.make_binding(harness, identity, tools=ToolGrants(policy))``.
    ``state`` is the :class:`SessionState` preconditions read (a fresh one by default; the
    host updates it through :attr:`state`). ``predicates`` registers the named preconditions
    the document requires; a document naming one that is not registered is refused.
    ``findings`` keeps the reason code behind each refusal, by invocation id, in both modes.
    ``observer``, if given, sees every tool result the binding projects at ``after_tool``
    with :attr:`state`, so the host can record session facts (an identity lookup that
    succeeded, say) from the binding path itself; an observer that raises is a provider
    failure, handled by ``failure_policy`` like any other.
    """

    def __init__(
        self,
        policy: ToolGrantPolicy,
        *,
        mode: ProviderMode = ProviderMode.ENFORCE,
        failure_policy: FailurePolicy = DEFAULT_FAILURE_POLICY,
        state: SessionState | None = None,
        predicates: Mapping[str, Predicate] | None = None,
        inner: ToolCallPolicy | None = None,
        observer: ResultObserver | None = None,
    ) -> None:
        if not isinstance(policy, ToolGrantPolicy):
            raise ValueError("policy must be a ToolGrantPolicy")
        if not isinstance(mode, ProviderMode):
            raise ValueError("mode must be a ProviderMode")
        if not isinstance(failure_policy, FailurePolicy):
            raise ValueError("failure_policy must be a FailurePolicy")
        registered = dict(predicates or {})
        missing = sorted(policy.predicate_names() - set(registered))
        if missing:
            raise GrantDocumentError(
                f"the grant document requires unregistered predicate(s) {', '.join(missing)}"
            )
        self.policy = policy
        self.mode = mode
        self.failure_policy = failure_policy
        self.state = state if state is not None else SessionState()
        self.predicates: Mapping[str, Predicate] = MappingProxyType(registered)
        self.inner = inner
        self.observer = observer
        #: Deny decisions the grants would have returned in shadow mode, in order.
        self.shadow_decisions: list[te.ToolPolicyDecision] = []
        self._findings: dict[str, str] = {}
        self._denials: dict[str, GrantVerdict] = {}
        self._granted: set[str] = set()
        self._lock = threading.Lock()

    @classmethod
    def from_file(cls, path: str | os.PathLike[str], **options: object) -> ToolGrants:
        """Load the grant document at ``path`` and build the provider over it."""
        return cls(ToolGrantPolicy.from_file(path), **options)  # type: ignore[arg-type]

    @property
    def shadow(self) -> bool:
        return self.mode is ProviderMode.SHADOW

    @property
    def findings(self) -> Mapping[str, str]:
        """The rule behind each refusal by invocation id: the grants' own, and ``inner``'s."""
        merged: dict[str, str] = {}
        inner_findings = getattr(self.inner, "findings", None)
        if isinstance(inner_findings, Mapping):
            merged.update(inner_findings)
        with self._lock:
            merged.update(self._findings)
        return merged

    def granted(self, invocation_id: str) -> bool:
        """Whether the grants let ``invocation_id`` through (in shadow mode: every call)."""
        with self._lock:
            return invocation_id in self._granted

    def denial(self, invocation_id: str) -> GrantVerdict | None:
        """The grants' deny verdict for ``invocation_id`` (also in shadow mode), or ``None``.

        A host that writes its own tool result for a refused call can build it from the
        verdict's ``code`` and ``argument``; neither carries an argument value."""
        with self._lock:
            return self._denials.get(invocation_id)

    def evaluate(self, tool_name: str, arguments: Mapping[str, object]) -> GrantVerdict:
        """The verdict for a call with this tool and these arguments, outside the binding."""
        call = GrantedCall("evaluate", tool_name, MappingProxyType(dict(arguments)))
        return self.policy.evaluate(call, self.state, self.predicates)

    # -- tool_ecosystem operations ---------------------------------------------------------

    def validate_tool_call(self, request: te.ToolCallValidationRequest) -> te.ValidatedToolCall:
        if self.inner is not None:
            return self.inner.validate_tool_call(request)
        return te.ValidatedToolCall(
            call=request.call, normalized_arguments=dict(request.call.arguments), adjustments=()
        )

    def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
        call = request.call.call
        verdict = self._verdict(call, request.call.normalized_arguments)
        refused = self._refusal(call.invocation_id, verdict)
        if refused is not None:
            return refused
        if self.inner is None:
            return te.ToolPolicyDecision(
                disposition=te.ToolPolicyDisposition.ALLOW,
                reason=verdict.reason,
                authorization=te.ToolAuthorization(
                    decision_id=f"tool-grants:{call.invocation_id}",
                    invocation_id=call.invocation_id,
                    tool_id=call.tool_id,
                    tool_name=call.tool_name,
                    catalog_revision=call.catalog_revision,
                    effective_arguments=dict(request.call.normalized_arguments),
                ),
            )
        decision = self.inner.authorize_tool_call(request)
        authorization = decision.authorization
        if (
            decision.disposition is te.ToolPolicyDisposition.ALLOW
            and authorization is not None
            and not _json_equal(
                dict(authorization.effective_arguments), dict(request.call.normalized_arguments)
            )
        ):
            # The inner provider rewrote the call: the rewrite must be granted too.
            rewritten = self._refusal(
                call.invocation_id, self._verdict(call, authorization.effective_arguments)
            )
            if rewritten is not None:
                return rewritten
        return decision

    def project_tool_result(
        self, request: te.ToolResultProjectionRequest
    ) -> te.ToolResultProjection:
        if self.observer is not None:
            self.observer(self.state, request)
        if self.inner is not None:
            return self.inner.project_tool_result(request)
        return _text_projection(request)

    # -- internals -------------------------------------------------------------------------

    def _verdict(self, call: te.ToolCall, arguments: Mapping[str, object]) -> GrantVerdict:
        granted = GrantedCall(
            invocation_id=call.invocation_id,
            tool_name=call.tool_name,
            arguments=MappingProxyType(dict(arguments)),
        )
        return self.policy.evaluate(granted, self.state, self.predicates)

    def _refusal(self, invocation_id: str, verdict: GrantVerdict) -> te.ToolPolicyDecision | None:
        """The deny to return, or ``None`` to proceed (always ``None`` in shadow mode)."""
        if verdict.allowed:
            with self._lock:
                self._granted.add(invocation_id)
            return None
        denied = te.ToolPolicyDecision(
            disposition=te.ToolPolicyDisposition.DENY, reason=verdict.reason
        )
        with self._lock:
            self._findings[invocation_id] = verdict.code.value
            self._denials[invocation_id] = verdict
            if self.shadow:
                self.shadow_decisions.append(denied)
                self._granted.add(invocation_id)
        return None if self.shadow else denied


class GrantedToolEcosystem(ToolGrants):
    """A complete ``ToolEcosystemProvider`` whose tool calls are limited by grants.

    Federation, catalog contribution and execution are delegated to ``inner``; validation,
    authorization and projection go through :class:`ToolGrants`. ``execute_tool`` refuses an
    authorization for a call the grants did not let through, so the execution path cannot
    bypass them.
    """

    inner: te.ToolEcosystemProvider

    def __init__(
        self,
        policy: ToolGrantPolicy,
        *,
        inner: te.ToolEcosystemProvider,
        mode: ProviderMode = ProviderMode.ENFORCE,
        failure_policy: FailurePolicy = DEFAULT_FAILURE_POLICY,
        state: SessionState | None = None,
        predicates: Mapping[str, Predicate] | None = None,
        observer: ResultObserver | None = None,
    ) -> None:
        if inner is None:
            raise ValueError("GrantedToolEcosystem needs an inner ToolEcosystemProvider")
        super().__init__(
            policy,
            mode=mode,
            failure_policy=failure_policy,
            state=state,
            predicates=predicates,
            inner=inner,
            observer=observer,
        )

    async def discover_remote_tools(
        self, request: te.RemoteToolDiscoveryRequest
    ) -> te.RemoteToolDiscoveryResult:
        return await self.inner.discover_remote_tools(request)

    async def resolve_remote_auth(self, request: te.RemoteAuthRequest) -> te.RemoteAuthState:
        return await self.inner.resolve_remote_auth(request)

    def build_remote_auth_headers(
        self, target: te.RemoteAuthTarget, state: te.RemoteAuthState
    ) -> te.RemoteAuthHeaders:
        return self.inner.build_remote_auth_headers(target, state)

    async def invoke_remote_tool(
        self, request: te.RemoteToolInvocationRequest
    ) -> te.NativeToolResult:
        return await self.inner.invoke_remote_tool(request)

    async def close_remote_sessions(
        self, request: te.RemoteSessionCloseRequest
    ) -> te.RemoteSessionCloseResult:
        return await self.inner.close_remote_sessions(request)

    async def contribute_tool_catalog(
        self, request: te.ToolCatalogRequest
    ) -> te.ToolCatalogContribution:
        return await self.inner.contribute_tool_catalog(request)

    def execute_tool(
        self, request: te.ToolExecutionRequest
    ) -> AsyncIterator[te.ToolExecutionEvent]:
        if not self.granted(request.authorization.invocation_id):
            raise te.ToolAuthorizationError("the call was not authorized through the grants")
        return self.inner.execute_tool(request)


__all__ = [
    "GRANT_FORMAT",
    "ArgumentGrant",
    "GrantCode",
    "GrantDocumentError",
    "GrantEffect",
    "GrantVerdict",
    "GrantedCall",
    "GrantedToolEcosystem",
    "Predicate",
    "Requirement",
    "ResultObserver",
    "SessionState",
    "ToolCallPolicy",
    "ToolGrant",
    "ToolGrantPolicy",
    "ToolGrants",
]
