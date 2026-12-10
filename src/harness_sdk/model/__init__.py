"""The data model.  `Message` is the pilot entity; the rest follow the same bar.

Design rationale is recorded in `harness_sdk.model.message`.
"""

from harness_sdk.model.message import (
    CANONICAL_ROLES,
    GAP_REGISTER_KEYS,
    MODELLED_FIELD_KEYS,
    ROLE_ASSISTANT,
    ROLE_SYSTEM,
    ROLE_TOOL_RESULT,
    ROLE_USER,
    AssistantMessage,
    ContentBlock,
    ImageBlock,
    Message,
    MessageInvariantError,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.model.wire import to_wire

__all__ = [
    "CANONICAL_ROLES",
    "GAP_REGISTER_KEYS",
    "MODELLED_FIELD_KEYS",
    "ROLE_ASSISTANT",
    "ROLE_SYSTEM",
    "ROLE_TOOL_RESULT",
    "ROLE_USER",
    "AssistantMessage",
    "ContentBlock",
    "ImageBlock",
    "Message",
    "MessageInvariantError",
    "SystemMessage",
    "TextBlock",
    "ThinkingBlock",
    "ToolCallBlock",
    "ToolResultBlock",
    "ToolResultMessage",
    "UserMessage",
    "to_wire",
]
