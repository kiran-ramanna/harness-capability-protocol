"""The memory dimension projected onto a wire, so a provider can live behind an API.

**This changes no contract.** ``protocol.py`` and ``models.py`` are untouched by this
module: no operation is added, moved or removed, no field's required-ness is relaxed,
and ``common/operations.py`` gains nothing. Every provider that conformed before this
module existed still conforms, and every obligation in the package docstring still
binds. What is added is a *binding* beside the contract — a total, mechanical
projection of the records the contract already publishes onto JSON, plus the stable
route names a service exposes them at.

WHY THIS BELONGS HERE AND NOT IN A HARNESS
------------------------------------------
An out-of-process memory service is already expressible without this module: a class
that calls HTTP inside ``load_session`` satisfies ``MemoryManagementProvider`` exactly
as well as one that reads a dict. That is *why* nothing in the contract had to change,
and under ``CONTRIBUTING.md`` § "Changing a contract" it is what makes a contract change
here **Class C** — the contract can express it, so the contract does not move.

What is *not* expressible without a published binding is the thing a harness-neutral
package exists for: **two independent implementations agreeing on the same bytes.** If
each harness invents its own JSON for ``SessionSnapshot``, then a memory service written
against one harness cannot be plugged into another, and the substitution story the
package docstring makes — "complete contracts can be registered, enumerated, bound and
swapped across harnesses" (``common/resolution.py``) — stops at the process boundary.
The codec below is derivable from ``models.py`` and from nothing else; no harness can
author it without guessing, and two harnesses guessing separately is the failure this
prevents.

The corroborating evidence, stated with its limits. ``harness_sdk.federation
.tool_ecosystem`` already models a capability served by an out-of-process endpoint
(``RemoteToolEndpoint``, ``protocol="mcp"``), so "a dimension reached over a wire" is
not a new idea in this package. A second harness (openclaw, TypeScript) selects
out-of-process capability providers by URL — ``remote.baseUrl`` / ``remote.apiKey`` /
``remote.headers`` in its memory-search config, parsed into typed responses in
``src/memory/embeddings-remote-provider.ts``. **But that is its embedding provider, not
its session state**: openclaw persists transcripts to SQLite and the filesystem, and no
session-state-over-HTTP construct was found in it. So this module does *not* claim a
second-harness need for a remote *session store*, and no Class B argument is made. It
claims only what is true: the shape is precedented, the contract is unchanged, and the
binding is optional.

DELIBERATELY OPTIONAL, AND DELIBERATELY TRANSPORTLESS
-----------------------------------------------------
Nothing in the package imports this module. A provider that never speaks HTTP never
loads it, and the dimension's own modules do not depend on it.

There is **no HTTP client here**, and that is not an omission. ``pyproject.toml``
declares ``dependencies = []`` and this package is a contracts library; opening sockets
is not its job. The codec produces and consumes ``dict`` objects that are JSON-safe, and
:mod:`~harness_sdk.substitution.memory_management.remote` takes the transport as a
caller-supplied ``Protocol``. A harness plugs in ``urllib``, ``httpx``, an in-process
loopback, or a test double, and this module never learns which.

SCOPE: CORE AND ``recall``, NOT THE OTHER THREE EXTENSIONS
----------------------------------------------------------
Bound here: ``load_session``, ``save_session`` (the core), and ``load_user_profile``,
``search_memory`` (the ``recall`` extension). ``compaction``, ``retention`` and
``learnings`` are **absent on purpose** — see :data:`ROUTES`, which names exactly four
routes and no more. Publishing a route for an operation nobody has served over a wire
would be authoring a shape rather than deriving one, and the core/extension split exists
precisely so a partial surface can be declared honestly. A remote provider built on this
binding therefore declares four operations and declines the rest.

ROUND-TRIP FIDELITY, INCLUDING WHERE IT IS NOT EXACT
-----------------------------------------------------
Every *typed* field round-trips exactly, including the four ``ContentBlock`` arms and
their nesting. Two escape hatches cannot, and pretending otherwise would be the silent
widening ``CONTRIBUTING.md`` obligation 4 warns about:

* ``ContinuationState.payload`` is typed ``Mapping[str, JsonValue]``, and ``JsonValue``'s
  only sequence arm is ``tuple``. A JSON array is therefore unambiguously a tuple, and
  decoding restores one. **Exact.**
* ``ToolCallBlock.arguments`` and ``Message.metadata`` are ``dict[str, Any]`` — untyped
  by construction. A JSON array cannot be resolved to ``list`` or ``tuple`` by the type,
  so decoding returns JSON's own answer, ``list``. **A tuple written into either of
  these comes back as a list.** Anything not JSON-native raises
  :class:`MemoryWireError` at encode time rather than being dropped.

FAILURES CROSS THE WIRE AS FAILURES
------------------------------------
The dimension's own rule is that "failures never silently turn into empty successes".
A transport is exactly where that rule is easiest to break, because an error response
and an empty result are both just JSON. :func:`encode_error` and :func:`raise_for_error`
carry the typed exception across by a closed code set, so a remote
``SessionConflictError`` is raised as ``SessionConflictError`` in the caller's process
and not returned as a save that quietly did nothing. An unrecognised code raises the
dimension's base error — never ``None``, and never a success.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, TypeVar

from harness_sdk.common.resolution import InterfaceVersion
from harness_sdk.model.codec import (
    CodecError,
    decode_identity,
    decode_json_value,
    decode_message,
    encode_identity,
    encode_json_value,
    encode_message,
    optional_integer,
    optional_number,
    optional_string,
    require_boolean,
    require_integer,
    require_mapping,
    require_sequence,
    require_string,
)
from harness_sdk.substitution.memory_management.models import (
    CompactionError,
    CompactionState,
    ContinuationState,
    HistoryEntry,
    MemoryManagementError,
    MemorySearchHit,
    MemorySearchRequest,
    MemorySearchResult,
    RecallError,
    RetentionError,
    SessionConflictError,
    SessionLineage,
    SessionLoadRequest,
    SessionLoadResult,
    SessionPersistenceError,
    SessionReference,
    SessionSaveRequest,
    SessionSaveResult,
    SessionSnapshot,
    SessionState,
    SessionStateError,
    SnapshotDurability,
    UserMemoryScope,
    UserProfile,
    UserProfileRequest,
    UserProfileResult,
)

__all__ = [
    "ERROR_CODES",
    "CAPABILITIES_ROUTE",
    "ROUTES",
    "VERSION_FIELD",
    "WIRE_VERSION",
    "MemoryServiceCapabilities",
    "MemoryWireError",
    "decode_capabilities",
    "decode_error",
    "decode_memory_search_request",
    "decode_memory_search_result",
    "decode_session_load_request",
    "decode_session_load_result",
    "decode_session_save_request",
    "decode_session_save_result",
    "decode_user_profile_request",
    "decode_user_profile_result",
    "encode_capabilities",
    "encode_error",
    "encode_memory_search_request",
    "encode_memory_search_result",
    "encode_session_load_request",
    "encode_session_load_result",
    "encode_session_save_request",
    "encode_session_save_result",
    "encode_user_profile_request",
    "encode_user_profile_result",
    "raise_for_error",
    "route_for",
]

#: The binding's own version, distinct from ``InterfaceVersion`` (which versions the
#: *contract*) and from the package version. A service and a client may agree on the
#: contract and still disagree on the bytes, so the two are tracked apart — exactly the
#: argument ``InterfaceVersion``'s own docstring makes for keeping a dimension version
#: separate from a plugin-API version.
#:
#: **It is on the wire.** Every payload this module encodes carries it under
#: :data:`VERSION_FIELD`, and every payload it decodes is checked against it. An earlier
#: draft declared this constant, exported it, and transmitted it nowhere — which is the
#: precise failure it claims to prevent, wearing the costume of a fix. A version nobody
#: sends cannot detect anything, and the case it exists for is a service written later,
#: in another language, by someone who never reads this file.
WIRE_VERSION: Final = 1

#: The key :data:`WIRE_VERSION` travels under. Short because it is on every payload, and
#: reserved: no operation may use it for a field of its own.
VERSION_FIELD: Final = "v"

#: Operation name -> path. **Four entries, and that is the whole surface**; see the
#: module docstring's scope section for why ``compaction``, ``retention`` and
#: ``learnings`` are absent rather than stubbed. The operation names are the same
#: strings ``common/operations.py`` registers, so a descriptor's
#: ``supported_operations`` and a service's routes cannot drift apart under different
#: spellings.
ROUTES: Final[Mapping[str, str]] = {
    "load_session": "/v1/memory/load_session",
    "save_session": "/v1/memory/save_session",
    "load_user_profile": "/v1/memory/load_user_profile",
    "search_memory": "/v1/memory/search_memory",
}

#: Where a service answers "what do you implement, and what do you speak?".
#:
#: **Deliberately not in** :data:`ROUTES`. That map is operation-name → path;
#: :func:`route_for` reads it, and a conformance test asserts its exact contents are the
#: core and recall operations and nothing else. Capabilities is not an operation — no
#: Protocol declares it, no descriptor may list it — so putting it there would corrupt the
#: one map whose meaning is "operations this binding serves".
CAPABILITIES_ROUTE: Final = "/v1/memory/capabilities"

#: Wire code -> exception, closed. Ordered most-specific-first is irrelevant here
#: because lookup is exact; what matters is that it is *closed*, so a service cannot
#: invent a code that a client silently maps to success.
ERROR_CODES: Final[Mapping[str, type[MemoryManagementError]]] = {
    "session_state": SessionStateError,
    "session_conflict": SessionConflictError,
    "session_persistence": SessionPersistenceError,
    "compaction": CompactionError,
    "recall": RecallError,
    "retention": RetentionError,
    "memory_management": MemoryManagementError,
}

_CODE_FOR_TYPE: Final[Mapping[type[MemoryManagementError], str]] = {
    exception: code for code, exception in ERROR_CODES.items()
}


class MemoryWireError(MemoryManagementError):
    """A payload could not be encoded or decoded against this binding.

    Subclasses the dimension's own base rather than ``ValueError``: from a caller's
    seat a response it cannot parse is a failed memory operation, and it must land in
    the same ``except MemoryManagementError`` a backend failure would. Raising
    something outside the dimension's hierarchy is how a malformed response becomes an
    unhandled crash in a caller that correctly handled every failure the contract names.
    """




def _encode_session_reference(reference: SessionReference) -> dict[str, Any]:
    return {
        "identity": encode_identity(reference.identity),
        "segment_id": reference.segment_id,
    }


def _decode_session_reference(payload: object, where: str) -> SessionReference:
    body = require_mapping(payload, where)
    identity = decode_identity(body.get("identity"), f"{where}.identity")
    try:
        return SessionReference(
            identity=identity,
            segment_id=optional_string(body, "segment_id", where),
        )
    except ValueError as error:
        raise MemoryWireError(f"{where} is not a valid session reference: {error}") from error


def _encode_user_scope(scope: UserMemoryScope) -> dict[str, Any]:
    return {"identity": encode_identity(scope.identity)}


def _decode_user_scope(payload: object, where: str) -> UserMemoryScope:
    body = require_mapping(payload, where)
    return UserMemoryScope(identity=decode_identity(body.get("identity"), f"{where}.identity"))


# ---------------------------------------------------------------------------
# Session state
# ---------------------------------------------------------------------------


def _encode_history_entry(entry: HistoryEntry, where: str) -> dict[str, Any]:
    return {"entry_id": entry.entry_id, "message": encode_message(entry.message)}


def _decode_history_entry(payload: object, where: str) -> HistoryEntry:
    body = require_mapping(payload, where)
    return HistoryEntry(
        entry_id=require_string(body, "entry_id", where),
        message=decode_message(body.get("message"), f"{where}.message"),
    )


def _encode_lineage(lineage: SessionLineage) -> dict[str, Any]:
    return {
        "session_id": lineage.session_id,
        "segment_id": lineage.segment_id,
        "parent_segment_id": lineage.parent_segment_id,
    }


def _decode_lineage(payload: object, where: str) -> SessionLineage:
    body = require_mapping(payload, where)
    return SessionLineage(
        session_id=require_string(body, "session_id", where),
        segment_id=require_string(body, "segment_id", where),
        parent_segment_id=optional_string(body, "parent_segment_id", where),
    )


def _encode_continuation(continuation: ContinuationState) -> dict[str, Any]:
    return {
        "schema_id": continuation.schema_id,
        "schema_version": continuation.schema_version,
        "payload": encode_json_value(continuation.payload, "continuation.payload"),
    }


def _decode_continuation(payload: object, where: str) -> ContinuationState:
    body = require_mapping(payload, where)
    decoded = decode_json_value(require_mapping(body.get("payload", {}), f"{where}.payload"))
    return ContinuationState(
        schema_id=require_string(body, "schema_id", where),
        schema_version=require_integer(body, "schema_version", where, 0),
        payload=decoded,
    )


def _encode_compaction_state(state: CompactionState) -> dict[str, Any]:
    return {
        "last_input_tokens": state.last_input_tokens,
        "consecutive_failures": state.consecutive_failures,
        "compaction_count": state.compaction_count,
    }


def _decode_compaction_state(payload: object, where: str) -> CompactionState:
    body = require_mapping(payload, where)
    return CompactionState(
        last_input_tokens=optional_integer(body, "last_input_tokens", where),
        consecutive_failures=require_integer(body, "consecutive_failures", where, 0),
        compaction_count=require_integer(body, "compaction_count", where, 0),
    )


def _encode_session_state(state: SessionState) -> dict[str, Any]:
    return {
        "lineage": _encode_lineage(state.lineage),
        "history": [
            _encode_history_entry(entry, f"state.history[{index}]")
            for index, entry in enumerate(state.history)
        ],
        "continuation": _encode_continuation(state.continuation),
        "compaction": _encode_compaction_state(state.compaction),
    }


def _decode_session_state(payload: object, where: str) -> SessionState:
    body = require_mapping(payload, where)
    history = require_sequence(body.get("history", []), f"{where}.history")
    return SessionState(
        lineage=_decode_lineage(body.get("lineage"), f"{where}.lineage"),
        history=tuple(
            _decode_history_entry(item, f"{where}.history[{index}]")
            for index, item in enumerate(history)
        ),
        continuation=_decode_continuation(body.get("continuation"), f"{where}.continuation"),
        compaction=_decode_compaction_state(
            body.get("compaction", {}), f"{where}.compaction"
        ),
    )


def _encode_durability(durability: SnapshotDurability) -> str:
    return durability.value


def _decode_durability(payload: Mapping[str, Any], field: str, where: str) -> SnapshotDurability:
    raw = require_string(payload, field, where)
    try:
        return SnapshotDurability(raw)
    except ValueError as error:
        # Fails closed. Reading an unknown tier as TRANSIENT would let a service that
        # cannot honour durability at all report snapshots the caller then treats as
        # having survived a failure boundary — the exact "transient success may not be
        # reported as durable success" prohibition, arriving through the codec instead.
        raise MemoryWireError(
            f"{where}.{field} {raw!r} is not a durability this binding knows; "
            f"expected one of {', '.join(tier.value for tier in SnapshotDurability)}"
        ) from error


def _encode_snapshot(snapshot: SessionSnapshot) -> dict[str, Any]:
    return {
        "state": _encode_session_state(snapshot.state),
        "revision": snapshot.revision,
        "durability": _encode_durability(snapshot.durability),
        "saved_at_ms": snapshot.saved_at_ms,
    }


def _decode_snapshot(payload: object, where: str) -> SessionSnapshot:
    body = require_mapping(payload, where)
    return SessionSnapshot(
        state=_decode_session_state(body.get("state"), f"{where}.state"),
        revision=require_string(body, "revision", where),
        durability=_decode_durability(body, "durability", where),
        saved_at_ms=optional_integer(body, "saved_at_ms", where),
    )


# ---------------------------------------------------------------------------
# load_session
# ---------------------------------------------------------------------------


_Codec = TypeVar("_Codec", bound=Callable[..., Any])


def _as_wire_error(error: CodecError) -> MemoryWireError:
    """``model/codec.py``'s failure, in this dimension's own error family.

    The shared codec knows nothing about memory — correctly, since it encodes types no
    dimension owns. But a caller of this binding has ``except MemoryManagementError``
    around it, and a malformed identity arriving as a bare ``ValueError`` from a module
    they never imported would escape that. Translating at the public boundary, rather
    than inside each helper, is what keeps the promise without every call site
    remembering to.
    """
    return MemoryWireError(str(error))


def _require_supported_version(payload: object, where: str) -> None:
    """Refuse a payload from a wire version this binding does not speak.

    Checked *before* decoding rather than after, so a version mismatch is reported as
    itself instead of as whichever field happened to move between versions — which is
    the difference between "upgrade the service" and a bug hunt.

    A non-mapping falls through deliberately: the codec below names the real problem, and
    reporting "missing version" for a payload that is not an object at all would be
    misleading.
    """
    if not isinstance(payload, Mapping):
        return
    version = payload.get(VERSION_FIELD)
    if version is None:
        raise MemoryWireError(
            f"{where} carries no {VERSION_FIELD!r}; this binding speaks wire version "
            f"{WIRE_VERSION} and cannot assume an unversioned payload matches it"
        )
    if version != WIRE_VERSION:
        raise MemoryWireError(
            f"{where} is wire version {version!r}, but this binding speaks {WIRE_VERSION}"
        )


def _encodes(function: _Codec) -> _Codec:
    """Translate codec failures, and stamp the wire version onto the payload."""

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            payload = function(*args, **kwargs)
        except MemoryWireError:
            # Already this dimension's error; re-wrapping would restate the message and
            # bury the original position in the payload.
            raise
        except CodecError as error:
            raise _as_wire_error(error) from error
        return {VERSION_FIELD: WIRE_VERSION, **payload}

    return wrapper  # type: ignore[return-value]


def _decodes(function: _Codec) -> _Codec:
    """Check the wire version, then translate codec failures."""

    @functools.wraps(function)
    def wrapper(payload: Any, *args: Any, **kwargs: Any) -> Any:
        _require_supported_version(payload, getattr(function, "__name__", "payload"))
        try:
            return function(payload, *args, **kwargs)
        except MemoryWireError:
            raise
        except CodecError as error:
            raise _as_wire_error(error) from error

    return wrapper  # type: ignore[return-value]


@_encodes
def encode_session_load_request(request: SessionLoadRequest) -> dict[str, Any]:
    return {
        "session": _encode_session_reference(request.session),
        "minimum_durability": _encode_durability(request.minimum_durability),
    }


@_decodes
def decode_session_load_request(
    payload: object, where: str = "load_session request"
) -> SessionLoadRequest:
    body = require_mapping(payload, where)
    return SessionLoadRequest(
        session=_decode_session_reference(body.get("session"), f"{where}.session"),
        minimum_durability=_decode_durability(body, "minimum_durability", where),
    )


@_encodes
def encode_session_load_result(result: SessionLoadResult) -> dict[str, Any]:
    """``snapshot: null`` is a *successful* absent session, not a failure.

    The key is always present. Omitting it when absent would make "no session" and "a
    service that forgot the field" the same payload, and the dimension's own rule is
    that missing state stays distinguishable.
    """
    return {
        "snapshot": None if result.snapshot is None else _encode_snapshot(result.snapshot)
    }


@_decodes
def decode_session_load_result(
    payload: object, where: str = "load_session result"
) -> SessionLoadResult:
    body = require_mapping(payload, where)
    raw = body.get("snapshot")
    if raw is None:
        return SessionLoadResult()
    return SessionLoadResult(snapshot=_decode_snapshot(raw, f"{where}.snapshot"))


# ---------------------------------------------------------------------------
# save_session
# ---------------------------------------------------------------------------


@_encodes
def encode_session_save_request(request: SessionSaveRequest) -> dict[str, Any]:
    return {
        "session": _encode_session_reference(request.session),
        "state": _encode_session_state(request.state),
        "required_durability": _encode_durability(request.required_durability),
        "expected_revision": request.expected_revision,
    }


@_decodes
def decode_session_save_request(
    payload: object, where: str = "save_session request"
) -> SessionSaveRequest:
    body = require_mapping(payload, where)
    try:
        return SessionSaveRequest(
            session=_decode_session_reference(body.get("session"), f"{where}.session"),
            state=_decode_session_state(body.get("state"), f"{where}.state"),
            required_durability=_decode_durability(body, "required_durability", where),
            expected_revision=optional_string(body, "expected_revision", where),
        )
    except ValueError as error:
        # The two session ids disagreeing is a wire-level fault, not a programming error in
        # the service: it means the *sender* built an ambiguous save. Surfacing it as
        # `MemoryWireError` puts it in the same class as any other malformed payload, so a
        # server rejects it with a decodable error instead of a traceback.
        raise MemoryWireError(f"{where} is not a valid save request: {error}") from error


@_encodes
def encode_session_save_result(result: SessionSaveResult) -> dict[str, Any]:
    return {"snapshot": _encode_snapshot(result.snapshot), "created": result.created}


@_decodes
def decode_session_save_result(
    payload: object, where: str = "save_session result"
) -> SessionSaveResult:
    body = require_mapping(payload, where)
    if "created" not in body:
        # Required, not defaulted. `created` is how a caller learns a new segment record
        # appeared, and defaulting it to False would report every fresh session as an
        # update to one that already existed.
        raise MemoryWireError(f"{where}.created is required")
    return SessionSaveResult(
        snapshot=_decode_snapshot(body.get("snapshot"), f"{where}.snapshot"),
        created=require_boolean(body, "created", where, False),
    )


# ---------------------------------------------------------------------------
# load_user_profile
# ---------------------------------------------------------------------------


@_encodes
def encode_user_profile_request(request: UserProfileRequest) -> dict[str, Any]:
    return {"scope": _encode_user_scope(request.scope)}


@_decodes
def decode_user_profile_request(
    payload: object, where: str = "load_user_profile request"
) -> UserProfileRequest:
    body = require_mapping(payload, where)
    return UserProfileRequest(scope=_decode_user_scope(body.get("scope"), f"{where}.scope"))


@_encodes
def encode_user_profile_result(result: UserProfileResult) -> dict[str, Any]:
    profile = result.profile
    return {
        "profile": (
            None
            if profile is None
            else {"summary": profile.summary, "recent_facts": list(profile.recent_facts)}
        ),
        "revision": result.revision,
    }


@_decodes
def decode_user_profile_result(
    payload: object, where: str = "load_user_profile result"
) -> UserProfileResult:
    body = require_mapping(payload, where)
    raw = body.get("profile")
    if raw is None:
        return UserProfileResult(revision=optional_string(body, "revision", where))
    profile_body = require_mapping(raw, f"{where}.profile")
    summary = profile_body.get("summary")
    if not isinstance(summary, str):
        raise MemoryWireError(f"{where}.profile.summary must be a string")
    facts = require_sequence(profile_body.get("recent_facts", []), f"{where}.profile.recent_facts")
    for index, fact in enumerate(facts):
        if not isinstance(fact, str):
            raise MemoryWireError(f"{where}.profile.recent_facts[{index}] must be a string")
    return UserProfileResult(
        # `recent_facts` is a tuple on the record and its order is semantic ("ordered
        # recent facts"), so it is rebuilt in wire order and never sorted.
        profile=UserProfile(summary=summary, recent_facts=tuple(facts)),
        revision=optional_string(body, "revision", where),
    )


# ---------------------------------------------------------------------------
# search_memory
# ---------------------------------------------------------------------------


@_encodes
def encode_memory_search_request(request: MemorySearchRequest) -> dict[str, Any]:
    return {
        "scope": _encode_user_scope(request.scope),
        "query": request.query,
        "max_results": request.max_results,
        "minimum_score": request.minimum_score,
    }


@_decodes
def decode_memory_search_request(
    payload: object, where: str = "search_memory request"
) -> MemorySearchRequest:
    body = require_mapping(payload, where)
    query = body.get("query")
    if not isinstance(query, str):
        raise MemoryWireError(f"{where}.query must be a string")
    return MemorySearchRequest(
        scope=_decode_user_scope(body.get("scope"), f"{where}.scope"),
        query=query,
        max_results=optional_integer(body, "max_results", where),
        minimum_score=optional_number(body, "minimum_score", where),
    )


def _encode_hit(hit: MemorySearchHit) -> dict[str, Any]:
    return {
        "content": hit.content,
        "rank": hit.rank,
        "memory_id": hit.memory_id,
        "score": hit.score,
        "category": hit.category,
        "confidence": hit.confidence,
        "durability": hit.durability,
        "corpus": hit.corpus,
        "locator": hit.locator,
        "source": hit.source,
        "provenance": hit.provenance,
    }


def _decode_hit(payload: object, where: str) -> MemorySearchHit:
    body = require_mapping(payload, where)
    content = body.get("content")
    if not isinstance(content, str):
        raise MemoryWireError(f"{where}.content must be a string")
    rank = body.get("rank")
    if not isinstance(rank, int) or isinstance(rank, bool):
        raise MemoryWireError(f"{where}.rank must be an integer")
    return MemorySearchHit(
        content=content,
        rank=rank,
        memory_id=optional_string(body, "memory_id", where),
        score=optional_number(body, "score", where),
        category=optional_string(body, "category", where),
        confidence=optional_number(body, "confidence", where),
        durability=optional_string(body, "durability", where),
        corpus=optional_string(body, "corpus", where),
        locator=optional_string(body, "locator", where),
        source=optional_string(body, "source", where),
        provenance=optional_string(body, "provenance", where),
    )


@_encodes
def encode_memory_search_result(result: MemorySearchResult) -> dict[str, Any]:
    return {"hits": [_encode_hit(hit) for hit in result.hits]}


@_decodes
def decode_memory_search_result(
    payload: object, where: str = "search_memory result"
) -> MemorySearchResult:
    body = require_mapping(payload, where)
    hits = require_sequence(body.get("hits", []), f"{where}.hits")
    # Wire order is preserved, never re-sorted by `rank`. "Tuple order is semantic" is
    # the dimension's rule, and a codec that sorted would be inventing a ranking the
    # service did not send whenever two hits share a rank.
    return MemorySearchResult(
        hits=tuple(_decode_hit(item, f"{where}.hits[{index}]") for index, item in enumerate(hits))
    )


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


@_encodes
def encode_error(error: MemoryManagementError) -> dict[str, Any]:
    """A typed failure, as the payload a service returns instead of a result.

    An exception this binding does not know is carried as the dimension's base rather
    than as a success or a bare 500 — the caller still gets a ``MemoryManagementError``,
    which is what its ``except`` clause is written for.
    """
    code = _CODE_FOR_TYPE.get(type(error))
    if code is None:
        # Most-derived first. The exact-type lookup above handles every case the
        # hierarchy has today — seven direct children of MemoryManagementError, so an
        # isinstance walk would find exactly one match and any order would do. That is a
        # property of the current hierarchy, not of this code, and the day one of these
        # becomes a subclass of another (SessionConflictError under
        # SessionPersistenceError is the natural one) an unordered walk starts returning
        # whichever came first in dict insertion order. Sorting by MRO depth makes the
        # answer depend on the hierarchy rather than on how ERROR_CODES happens to be
        # written.
        candidates = sorted(
            (
                (candidate, candidate_code)
                for candidate, candidate_code in _CODE_FOR_TYPE.items()
                if candidate is not MemoryManagementError and isinstance(error, candidate)
            ),
            key=lambda pair: len(pair[0].__mro__),
            reverse=True,
        )
        if candidates:
            code = candidates[0][1]
    return {"error": {"code": code or "memory_management", "message": str(error)}}


@_decodes
def decode_error(payload: object, where: str = "error") -> MemoryManagementError | None:
    """The failure a payload carries, or ``None`` if it carries none.

    Returns rather than raises so a caller can ask "is this an error?" without control
    flow; :func:`raise_for_error` is the raising form and is what a client should use.
    """
    if not isinstance(payload, Mapping):
        return None
    raw = payload.get("error")
    if raw is None:
        return None
    body = require_mapping(raw, where)
    code = body.get("code")
    message = body.get("message")
    exception = ERROR_CODES.get(code) if isinstance(code, str) else None
    if exception is None:
        return MemoryManagementError(
            f"the memory service reported an error this binding does not know "
            f"(code={code!r}): {message if isinstance(message, str) else raw!r}"
        )
    return exception(message if isinstance(message, str) else "")


def raise_for_error(payload: object, where: str = "error") -> None:
    """Raise the typed failure a payload carries. A no-op when it carries none."""
    error = decode_error(payload, where)
    if error is not None:
        raise error


# ---------------------------------------------------------------------------
# Capabilities -- what a service implements, discovered rather than assumed
# ---------------------------------------------------------------------------


def _required_integer(body: Mapping[str, Any], field: str, where: str) -> int:
    """An integer that must be *present*, with no default standing in for a missing one.

    ``codec.require_integer`` takes a default, which is right for fields like
    ``consecutive_failures`` where zero is the honest reading of absence. It is wrong here:
    a capabilities response with no ``wire_version`` has not told us it speaks version 0, it
    has failed to answer the one question the endpoint exists for, and defaulting would turn
    a broken service into a confidently-registered one.
    """
    if field not in body:
        raise MemoryWireError(f"{where}.{field} is required")
    return require_integer(body, field, where, 0)


@dataclass(frozen=True)
class MemoryServiceCapabilities:
    """What one memory service implements and which versions it speaks.

    This exists because without it two resolution checks are vacuous. A harness that
    fabricates a remote descriptor locally -- a constant operation set, a hardcoded
    ``interface_version`` -- has both sides of every compatibility comparison originate in
    the same process, so the check whose entire job is catching a service built against an
    older contract compares the harness to itself and always passes.

    The concrete failure that permits: a team implements the core only, the harness declares
    core *and* recall on their behalf, a recall request resolves *to* them, and it fails at
    call time with a 404 instead of being declined at resolution with a reason. The
    declare-only-what-you-implement rule is enforced meticulously for in-process providers
    and was silently broken for every remote one.

    ``operations`` is what the *service* says it implements, and a service that derives it
    by introspecting its provider (:func:`~...remote.supported_operations`) rather than by
    retyping a list cannot drift from what it actually serves.
    """

    wire_version: int
    interface_version: InterfaceVersion
    operations: frozenset[str]

    def __post_init__(self) -> None:
        wire_version: object = self.wire_version
        if not isinstance(wire_version, int) or isinstance(wire_version, bool):
            raise ValueError("MemoryServiceCapabilities.wire_version must be an int")
        if not isinstance(self.interface_version, InterfaceVersion):
            raise ValueError(
                "MemoryServiceCapabilities.interface_version must be an InterfaceVersion"
            )
        unknown = set(self.operations) - set(ROUTES)
        if unknown:
            # A service may implement fewer operations than this binding carries. It may
            # not claim more: an operation with no route cannot be called, so advertising
            # one would produce a descriptor the harness resolves to and then cannot reach.
            raise ValueError(
                "MemoryServiceCapabilities.operations names "
                f"{sorted(unknown)}, which this binding has no route for; it carries "
                + ", ".join(sorted(ROUTES))
            )


@_encodes
def encode_capabilities(capabilities: MemoryServiceCapabilities) -> dict[str, Any]:
    return {
        "wire_version": capabilities.wire_version,
        "interface_version": {
            "major": capabilities.interface_version.major,
            "minor": capabilities.interface_version.minor,
        },
        "operations": sorted(capabilities.operations),
    }


@_decodes
def decode_capabilities(
    payload: object, where: str = "capabilities"
) -> MemoryServiceCapabilities:
    body = require_mapping(payload, where)
    version_body = require_mapping(body.get("interface_version"), f"{where}.interface_version")
    operations = require_sequence(body.get("operations"), f"{where}.operations")
    try:
        return MemoryServiceCapabilities(
            wire_version=_required_integer(body, "wire_version", where),
            interface_version=InterfaceVersion(
                major=_required_integer(
                    version_body, "major", f"{where}.interface_version"
                ),
                minor=_required_integer(
                    version_body, "minor", f"{where}.interface_version"
                ),
            ),
            operations=frozenset(
                require_string({"op": item}, "op", f"{where}.operations[{index}]")
                for index, item in enumerate(operations)
            ),
        )
    except ValueError as error:
        raise MemoryWireError(f"{where} is not valid capabilities: {error}") from error


def route_for(operation: str) -> str:
    """The path ``operation`` is served at.

    Raises ``KeyError`` for an operation this binding does not carry, which is the
    honest answer for ``compact`` or ``prune_sessions`` — see the module docstring's
    scope section. A default path would advertise a route no service implements.
    """
    return ROUTES[operation]
