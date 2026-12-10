"""The provider-facing projection.  LOSSY BY CONSTRUCTION.

Q5 resolved that `Message` is the INTERNAL representation, not the wire shape.
Field-verified harnesses commonly model internal messages and convert at the
edge.  Internal-only roles and context-exclusion flags are structurally
unsendable to a provider, so the internal representation is their only valid
home.

The wire form is therefore reached by an ADAPTER, not by a union and not by a
second co-equal type.  The published whole-payload assembly interface makes the
same move: it resolves four native return shapes to one published type at the
adapter boundary, with no union type (design rule R3: the published return type
is one type).

It also has to be an adapter rather than a type because R3's barred example is
precisely this question: `Payload = Union[str,
list[Message]]`, ruled reconciliation because "the arms are ufo versus camel."
A single type that is both internal and wire is already excluded.

WHAT THIS PROJECTION DESTROYS
-----------------------------
The published target type of whole-payload assembly is `list[dict[str, str]]`.
Content is a `str`.  Projecting a Message through it keeps `role` and flattened text, and drops:

  * ImageBlock          -- base64 data and mime type, entirely
  * ThinkingBlock       -- the whole block
  * ToolCallBlock       -- id, name, arguments
  * ToolResultBlock     -- tool_call_id, tool_name, is_error, nested content
  * author              -- no wire slot exists
  * metadata            -- no wire slot exists

The escape hatch cannot rescue any of it: `dict[str, str]` has no room.

PREDICTED LIMITATION.  `WholePayloadAssembly` therefore does NOT survive
the role remap losslessly.  That is an observation about a frozen published
interface; it is reported, not fixed.  Any change to that signature is a
versioned contract change.
"""


from harness_sdk.model.message import Message


def to_wire(messages: list[Message]) -> list[dict[str, str]]:
    """Project internal Messages to the published `list[dict[str, str]]` shape.

    Every element carries "role" and "content" keys, as
    `WholePayloadAssembly.assemble`'s docstring requires: "Each element is a
    dict with at minimum 'role' and 'content' keys ... The list is ordered:
    element 0 is the first message to be sent."

    Ordering is list position.  Nothing in this model carries a timestamp, and
    nothing needs to: transport timestamps are not required for ordering here
    and belong in the gap register.

    This function is deliberately not a method on Message.  Message is the
    internal type; making the wire form a method would blur exactly the
    boundary Q5 drew.
    """
    return [{"role": message.role, "content": message.text} for message in messages]
