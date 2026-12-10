"""Message -- the authored data model for the noun that crosses the context-assembly seam.

AUTHORED DESIGN, NOT AN EXTRACTION.  Every decision in this file is ours.  It is
informed by pin-verified evidence from a survey of message shapes
and it cites that evidence, but no part of it was derived mechanically from
that survey.  Do not describe it as derived from the corpus.

The six modelling decisions are stated in the docstrings below.  This file is the
enforceable form of those decisions.

SCOPE (Q5).  This is the INTERNAL representation.  It is not the provider-facing
wire shape.  The wire projection lives in `harness_sdk/model/wire.py` and is
LOSSY BY CONSTRUCTION -- see that module for the enumerated loss.

R9.  Python 3.11, standard library only: `dataclasses`, `typing`. Built-in
generics and `X | Y` unions are used throughout. No pydantic, no
validation library -- every invariant below is a hand-written runtime check,
because annotations are inert at runtime and the corpus's harnesses all get
their enforcement from pydantic or TypeScript, which R9 denies us.

MUTATION CAVEAT.  These are plain dataclasses, not frozen ones, because
`content` and `metadata` are naturally mutable containers and a frozen dataclass
holding a `dict` is neither genuinely immutable nor hashable.  Invariants are
checked at construction (`__post_init__`) and re-checkable at any time via
`validate()`.  Code that mutates `content` or `role` after construction MUST
call `validate()` again; nothing in the language enforces that for us.
"""

from dataclasses import dataclass, field
from typing import Any, ClassVar


class MessageInvariantError(ValueError):
    """A Message or ContentBlock violates one of the stated invariants.

    Raised at construction and by `validate()`.  A distinct type (rather than
    bare ValueError) so that conformance fixtures can distinguish an invariant
    violation from an unrelated argument error.
    """


# --------------------------------------------------------------------------
# Roles (Q1)
# --------------------------------------------------------------------------
# `role` is a `str`, not an Enum.  The role set is OPEN, on three independent
# pieces of evidence:
#
#   1. The published history-retention interface documents its
#      `role: str` parameter's values as 'e.g. "user", "assistant", "human",
#      "gpt"' -- four values, two of which are harness-specific conventions.
#      The published interface already treats the set as open.
#   2. Extensible message registries admit implementation-defined message
#      types in addition to canonical roles.  A closed enum would prevent an
#      adapter from preserving those roles.
#   3. The published history-retention interface already treats
#      `role: str` as a generalisation over six divergent mechanisms.
#
# The canonical four below are the roles this model narrows content for.  A
# Message with any other role is legal and is represented by the `Message` base
# class, which applies no per-arm narrowing.

ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
ROLE_TOOL_RESULT = "toolResult"

CANONICAL_ROLES = frozenset(
    {ROLE_SYSTEM, ROLE_USER, ROLE_ASSISTANT, ROLE_TOOL_RESULT}
)

#: Keys the escape hatch may never carry because the model already models them
#: (metadata obligation 1).  Deliberately narrow: only names that would shadow
#: an actual field of Message or of a ContentBlock.
MODELLED_FIELD_KEYS = frozenset(
    {"role", "content", "author", "metadata", "tool_call_id", "arguments"}
)

#: Keys the escape hatch may never carry because they belong to an entity this
#: model does not model (metadata obligation 4).  Model invocation and execution
#: environment are modelled elsewhere, so they may not be smuggled through
#: `metadata` either.
GAP_REGISTER_KEYS = frozenset(
    {
        # model invocation
        "api",
        "provider",
        "model",
        "responseModel",
        "responseId",
        "diagnostics",
        "usage",
        "stopReason",
        "errorMessage",
        "errorCode",
        "errorType",
        "errorBody",
        # message envelope
        "timestamp",
        # assembly control
        "excludeFromContext",
        # block-level provider protocol
        "textSignature",
        "thinkingSignature",
        "thoughtSignature",
        "redacted",
        "executionMode",
    }
)

#: Separator used when flattening several TextBlocks into one string.
#: `designed` -- llamaindex joins its TextBlocks to build the `content`
#: property but the separator it uses is not something this work verified, so
#: the choice is ours and is stated rather than implied.
TEXT_JOIN = "\n"


# --------------------------------------------------------------------------
# Content blocks (Q2, Q4)
# --------------------------------------------------------------------------


@dataclass
class ContentBlock:
    """Base for every content block.  Never instantiated directly.

    Content is a LIST OF BLOCKS on every Message (Q2, option B').  A bare
    string is not a content arm: the string form is recovered by projection
    (`Message.text`) and supplied by constructor (`Message.from_text`).

    `derived` -- llamaindex `ChatMessage.blocks: list[ContentBlock]`
    (llama-index-core/llama_index/core/base/llms/types.py:1159) and
    block-oriented message schemas.  A uniform list preserves mixed-content
    order while `Message.text` supplies the string projection.
    """


@dataclass
class TextBlock(ContentBlock):
    """Text.

    `derived` -- typed text blocks carrying a `text` string; llamaindex
    `TextBlock`.

    Provider-specific text signatures are NOT carried: provider protocol, gap
    register.
    """

    text: str


@dataclass
class ImageBlock(ContentBlock):
    """An image, carried inline.

    `derived` -- inline image blocks carrying base64 `data` and a MIME type;
    autogen `Image` inside
    `UserMessage.content: Union[str, List[Union[str, Image]]]`.

    `data` is the base64 payload.  We do not model a URL arm: no harness in the
    corpus declared one at field level.
    """

    data: str
    mime_type: str


@dataclass
class ThinkingBlock(ContentBlock):
    """Model reasoning, interleaved with other assistant content.

    `derived` -- block-oriented schemas carry `thinking`, an optional
    signature and redaction state inside `AssistantMessage.content`; autogen
    uses `AssistantMessage.thought: str | None`.

    The two mechanisms disagree: one uses a block, autogen a field.  R3 bars
    unioning them.  We take the block because block -> field is lossy when
    thinking is interleaved with text and tool calls.  That ordering is real
    information a single Optional[str] cannot express, while field -> block is
    lossless.  This is a recorded divergence.

    Field name `thinking` follows the block mechanism.  autogen's `thought` is
    a naming divergence.

    `thinkingSignature?` and `redacted?` are NOT carried: provider protocol,
    gap register.  Dropping `redacted` means we cannot distinguish redacted
    thinking from ordinary thinking.  That loss is real and is enumerated.
    """

    thinking: str


@dataclass
class ToolCallBlock(ContentBlock):
    """A request to execute a tool, carried inside assistant content (Q4).

    `derived` -- typed tool-call blocks carrying `id`, `name` and parsed
    arguments; autogen `FunctionCall` (`@dataclass`, `id: str`,
    `arguments: str`, `name: str`) at pin 027ecf0.

    THIS IS NOT A TOOL DATA MODEL.  Tool definitions, schema catalogs and
    availability sets are R4-parked and are not modelled here.  A tool call
    carried as message content is inside the Message evidence; a Tool entity
    is not.  The line between them is deliberate.

    `arguments` is `Dict[str, Any]`, i.e. PARSED.  The corpus disagrees:
    mapping-based schemas, including `args: Dict[str, Any]` and
    `params: dict[str, Any]` observed at seams in two harnesses, oppose
    autogen's unparsed `arguments: str`.  The mapping form is the only
    side with seam presence.  R3 bars unioning them; the divergence is
    recorded.

    Consequence that must be handled by adapters, not by this type: a dict
    cannot hold malformed JSON, which autogen's `str` can.  An adapter that
    receives unparseable tool arguments MUST surface an error -- never silently
    drop or empty them.  That obligation is enforced by the conformance
    fixture, not by this dataclass.

    Provider-specific thought signatures and execution modes are NOT carried:
    provider protocol and execution environment respectively, both gap
    register.
    """

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResultBlock(ContentBlock):
    """The outcome of one tool call (Q4, amendment option 3).

    `derived` -- typed tool-result messages carrying a call id, tool name,
    text-or-image content and an error flag; autogen
    `FunctionExecutionResult { content: str; name: str; call_id: str;
    is_error: bool | None }`.

    Why a BLOCK rather than fields on the arm: the two harnesses disagree on
    multiplicity.  autogen batches -- `FunctionExecutionResultMessage.content:
    List[FunctionExecutionResult]`, N results in one message.  Another schema
    carries one call id and one result per message.  A block list holds both
    losslessly: the singular form is the length-one case, autogen the length-N
    case.  Fields on the arm would make autogen's grouping unrepresentable.

    CORRELATION.  `tool_call_id` matches a `ToolCallBlock.id`.  Both source
    schemas agree that the call id links a result to its request.  That is why
    no Message carries an `id` of its own: the corpus's identifier identifies
    the CALL, not the message.

    `is_error` is a flag, not a `Union[Ok, Error]`.  Two harnesses declare a
    flag, with autogen using `is_error: bool | None`.
    Design rule R3's worked example uses `Union[Ok, Error]`; that shape
    remains permitted, but the evidence prefers the flag, so the flag is
    `derived` and the union would have been authored.

    `content` nests text and image blocks -- NOT a flat `str`.  autogen says
    `content: str`, while the block form permits text and image content.  R3
    bars a union.  Blocks win on the same asymmetry that decided Q2:
    `str -> blocks` is lossless (one TextBlock), while `blocks -> str` destroys
    an image and tools that return screenshots are ordinary.  Recorded as a
    divergence.
    """

    tool_call_id: str
    tool_name: str
    is_error: bool = False
    content: list[ContentBlock] = field(default_factory=list)

    #: Anti-recursion bound.  `derived`, not an authored guardrail: result
    #: content is limited to text and image blocks.  Without this bound a
    #: ToolResultBlock could contain another ToolResultBlock.
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = (TextBlock, ImageBlock)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Re-check this block's invariants.  Raises MessageInvariantError."""
        tool_call_id: object = self.tool_call_id
        if not isinstance(tool_call_id, str) or not tool_call_id:
            raise MessageInvariantError(
                "ToolResultBlock.tool_call_id must be a non-empty str; a tool "
                "result that cannot be correlated to its call is not "
                "representable"
            )
        _require_permitted_blocks(
            self.content, self.PERMITTED_BLOCKS, "ToolResultBlock.content"
        )


# --------------------------------------------------------------------------
# Messages (Q1 option D, Q3, Q6)
# --------------------------------------------------------------------------


@dataclass
class Message:
    """One message.  The common shape, and the carrier for non-canonical roles.

    Q1 resolved to option D: a common base carrying `role`, `content` and
    `author`, PLUS per-role arms that narrow which block types their content
    admits.  Both subclass-based and discriminated-union message schemas use
    this structure.  It supports an open base while allowing canonical roles
    to narrow content.

    This base class is directly instantiable, and that is deliberate: the role
    set is open (see ROLE_SYSTEM above), so a Message with role "human" or
    "gpt" -- both named in the published interface's own docstring -- must be
    constructible.  The base applies NO per-arm block narrowing.  The four arms
    below do.

    FIELD PROVENANCE:
      role     -- `derived`.  Generalisation over six mechanisms.
      content  -- `derived`.  llamaindex `blocks`; typed content arrays.
                  Single-harness for the *list-of-blocks* shape at seam level
                  (no block type appears in any of the 146 resolved method
                  signatures), so the generalisation is real and is labelled.
      author   -- `derived`.  Generalisation of autogen `source: str` and
                  langchain `name: str | None`.  The same move as for
                  `role: str`.
      metadata -- `designed`.  The only designed field in this model.  It
                  conforms to the published `**metadata: Any` / `**context:
                  Any` convention of the published fragment-contribution
                  interface, itself designed by direct analogy.
    """

    role: str
    content: list[ContentBlock] = field(default_factory=list)

    #: Which participant produced this message, where a harness distinguishes
    #: participants that share a role (Q3).  A bare `str`, not a structured
    #: Participant: `str` is what both harnesses that have this field declare,
    #: and anything richer is authored with no backing.
    #:
    #: Absent in three of five harnesses with field-level evidence.  An adapter
    #: for a harness without this field leaves it None, which is lossless in
    #: both directions.
    #:
    #: OBLIGATION 1: `author` MUST NOT encode role.  autogen's own
    #: `source="user"` at three caller sites is exactly this abuse.  Enforced
    #: below.
    #: OBLIGATION 2: `author` MUST survive any transformation that preserves
    #: content -- autogen propagates `source=message.source` across rebuilds.
    #: NOT enforceable by this type; enforced by the conformance fixture.
    author: str | None = None

    #: The escape hatch (Q6).  Receives the published `**metadata: Any` /
    #: `**context: Any` convention -- caller-supplied, model-opaque context,
    #: documented by the published history-retention interface as "session_id,
    #: message lists, token budgets, etc.  No shared shape across harnesses."
    #:
    #: Four obligations bound it:
    #:   1. MUST NOT carry anything the model already models.  Enforced below.
    #:   2. Values round-trip unchanged; the model never interprets them.
    #:   3. No stated invariant may depend on a metadata key.  This is a
    #:      constraint on US, checkable by review of this file: no `validate()`
    #:      anywhere reads a metadata VALUE.
    #:   4. MUST NOT carry a field belonging to an unmodelled entity.  Enforced
    #:      below via GAP_REGISTER_KEYS.  Without obligation 4 the hatch
    #:      becomes where every gap hides and the gap register stays
    #:      conveniently empty.
    #:
    #: Note on obligation 1 and the published convention: the published
    #: docstring says callers may pass "message lists" through `**metadata`.
    #: They do so because `retain_turn(role, content)` accepts only one turn.
    #: Rewritten over this model the history has a typed home, so obligation 1
    #: becomes satisfiable rather than conflicting.  Recorded in the design doc.
    metadata: dict[str, Any] = field(default_factory=dict)

    #: Set by arms.  None on the base, which accepts any role.
    CANONICAL_ROLE: ClassVar[str | None] = None
    #: Set by arms.  Empty on the base, which narrows nothing.
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = ()

    def __post_init__(self) -> None:
        self.validate()

    # -- invariants -------------------------------------------------------

    def validate(self) -> None:
        """Re-check every invariant on this message.

        Raises MessageInvariantError.  Call this after mutating `role`,
        `content` or `metadata`; construction calls it for you.
        """
        role: object = self.role
        if not isinstance(role, str) or not role:
            raise MessageInvariantError("Message.role must be a non-empty str")

        if self.CANONICAL_ROLE is not None and self.role != self.CANONICAL_ROLE:
            raise MessageInvariantError(
                f"{type(self).__name__}.role must be {self.CANONICAL_ROLE!r}, got {self.role!r}"
            )

        if self.author is not None:
            author: object = self.author
            if not isinstance(author, str) or not author:
                raise MessageInvariantError(
                    "Message.author must be None or a non-empty str"
                )
            if self.author in CANONICAL_ROLES:
                raise MessageInvariantError(
                    f"Message.author must not encode role (got {self.author!r}, which is a "
                    "canonical role value); author identifies WHICH "
                    "participant, role identifies WHAT KIND"
                )

        if not isinstance(self.content, list):
            raise MessageInvariantError("Message.content must be a list")
        for block in self.content:
            if not isinstance(block, ContentBlock):
                raise MessageInvariantError(
                    f"Message.content admits ContentBlock only, got {type(block).__name__!r}"
                )
        if self.PERMITTED_BLOCKS:
            _require_permitted_blocks(
                self.content,
                self.PERMITTED_BLOCKS,
                f"{type(self).__name__}.content",
            )

        self._validate_metadata()

    def _validate_metadata(self) -> None:
        if not isinstance(self.metadata, dict):
            raise MessageInvariantError("Message.metadata must be a dict")
        for key in self.metadata:
            if not isinstance(key, str):
                raise MessageInvariantError(
                    f"Message.metadata keys must be str, got {type(key).__name__!r}"
                )
            if key in MODELLED_FIELD_KEYS:
                raise MessageInvariantError(
                    f"metadata obligation 1: key {key!r} is already modelled as a "
                    "field; the escape hatch must not shadow the model"
                )
            if key in GAP_REGISTER_KEYS:
                raise MessageInvariantError(
                    f"metadata obligation 4: key {key!r} belongs to an unmodelled "
                    "entity (model invocation / execution environment, both "
                    "R4-parked).  Its home is the gap register, not the escape "
                    "hatch.  Drop it and enumerate the loss."
                )

    # -- projections ------------------------------------------------------

    @property
    def text(self) -> str:
        """Flatten this message's text blocks to one string.  LOSSY.

        The mechanism llamaindex uses -- `ChatMessage.content` is not a field
        but a computed property joining the TextBlocks (types.py:1159).  This
        is what keeps the published `content: str` seam working as a
        projection rather than a signature change.

        Drops image, thinking, tool-call and tool-result blocks entirely.
        """
        return TEXT_JOIN.join(
            block.text for block in self.content if isinstance(block, TextBlock)
        )

    # -- constructors -----------------------------------------------------

    @classmethod
    def from_text(
        cls,
        text: str,
        role: str | None = None,
        author: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> "Message":
        """Build a message whose content is one TextBlock.

        The ergonomic half of the Q2 decision: content is always a block list,
        and the common case is a one-line constructor rather than a union arm.
        """
        if role is None:
            role = cls.CANONICAL_ROLE
        if role is None:
            raise MessageInvariantError(
                "Message.from_text needs an explicit role when called on the "
                "base class; the arms supply their own"
            )
        return cls(
            role=role,
            content=[TextBlock(text=text)],
            author=author,
            metadata=dict(metadata) if metadata else {},
        )


@dataclass
class SystemMessage(Message):
    """Instructions to the model.

    `derived` -- autogen `SystemMessage(content: str, type: Literal[...])`;
    langchain `SystemMessage`; llamaindex `MessageRole.SYSTEM`.

    DIVERGENCE: one reference schema has no system arm and carries system
    instructions through a separate prompt channel.  Three of five harnesses
    model system as a message, so the arm is `derived`; the separate-channel
    mechanism is recorded as a divergence rather than reconciled.

    Content narrows to text only, following autogen's `content: str`.
    """

    role: str = ROLE_SYSTEM

    CANONICAL_ROLE: ClassVar[str | None] = ROLE_SYSTEM
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = (TextBlock,)


@dataclass
class UserMessage(Message):
    """A turn from the user or an upstream participant.

    `derived` -- role-tagged user messages carrying a string or text-and-image
    block content; autogen `UserMessage`; langchain `HumanMessage`.

    Content narrows to the complete text-and-image block set.
    """

    role: str = ROLE_USER

    CANONICAL_ROLE: ClassVar[str | None] = ROLE_USER
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = (TextBlock, ImageBlock)


@dataclass
class AssistantMessage(Message):
    """A turn produced by the model.

    `derived` -- role-tagged assistant messages carrying text, thinking and
    tool-call blocks; autogen `AssistantMessage`; langchain `AIMessage`.

    Content narrows to the declared text, thinking and tool-call set.  Tool
    CALLS live here, as content (Q4).  Tool RESULTS do not; they are
    ToolResultMessage's business.

    Additional model-invocation fields -- `api`, `provider`, `model`,
    `responseModel`, `responseId`, `diagnostics`, `usage`, `stopReason`,
    `errorMessage`, `errorCode`, `errorType`, `errorBody`, and `timestamp` --
    are NOT modelled and NOT carried in metadata.  R4 parks them in the gap
    register.
    """

    role: str = ROLE_ASSISTANT

    CANONICAL_ROLE: ClassVar[str | None] = ROLE_ASSISTANT
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = (
        TextBlock,
        ThinkingBlock,
        ToolCallBlock,
    )


@dataclass
class ToolResultMessage(Message):
    """The outcomes of one or more tool calls.

    `derived` -- role-tagged tool-result messages; autogen
    `FunctionExecutionResultMessage`; langchain `ToolMessage`.

    Content narrows to ToolResultBlock ONLY.  One block represents a singular
    result schema, while N blocks represent autogen's batch; both round-trip
    losslessly.
    """

    role: str = ROLE_TOOL_RESULT

    CANONICAL_ROLE: ClassVar[str | None] = ROLE_TOOL_RESULT
    PERMITTED_BLOCKS: ClassVar[tuple[type, ...]] = (ToolResultBlock,)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _require_permitted_blocks(
    blocks: list[ContentBlock], permitted: tuple[type, ...], where: str
) -> None:
    """Enforce a per-arm content narrowing.

    This is the runtime check that stands in for narrowing supplied by
    TypeScript discriminated unions and by autogen and langchain pydantic
    models.  R9 denies us both, and a dataclass annotated `List[TextBlock]`
    accepts a ToolCallBlock without complaint because annotations are inert.
    The conformance fixture proves the explicit check bites.
    """
    if not isinstance(blocks, list):
        raise MessageInvariantError(f"{where} must be a list")
    names = ", ".join(sorted(cls.__name__ for cls in permitted))
    for block in blocks:
        if not isinstance(block, permitted):
            raise MessageInvariantError(
                f"{where} admits {names} only, got {type(block).__name__}"
            )
