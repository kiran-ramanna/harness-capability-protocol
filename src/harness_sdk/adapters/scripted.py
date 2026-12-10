"""A scripted OpenAI-compatible model, for runs that must not reach a real endpoint.

:class:`ScriptedModel` is a shim upstream (:data:`~harness_sdk.adapters.shim.Upstream`).
It plays a fixed script of shell commands: while the conversation holds fewer tool
results than there are commands, it asks for the next command through whichever shell
tool the harness offers; then it answers with plain text. The step is read from the
conversation itself, so a harness that retries a request gets the same answer.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from harness_sdk.adapters.guard import DEFAULT_SHELL_TOOLS


def _shell_tool(body: Mapping[str, Any]) -> tuple[str, str, bool] | None:
    """``(tool name, argument name, takes an argv list)`` for the first offered shell tool."""
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if not isinstance(function, Mapping):
            continue
        name = function.get("name")
        bare = str(name).rsplit("__", 1)[-1]
        if bare not in DEFAULT_SHELL_TOOLS:
            continue
        parameters = function.get("parameters")
        properties = parameters.get("properties") if isinstance(parameters, Mapping) else None
        properties = properties if isinstance(properties, Mapping) else {}
        argument = DEFAULT_SHELL_TOOLS[bare]
        if argument not in properties:
            argument = next((a for a in ("command", "cmd") if a in properties), argument)
        schema = properties.get(argument)
        is_list = isinstance(schema, Mapping) and schema.get("type") == "array"
        return str(name), argument, is_list
    return None


class ScriptedModel:
    """Asks for ``commands`` in order through the offered shell tool, then says ``final``."""

    def __init__(self, commands: Sequence[str], final: str = "Done.", model: str = "scripted"):
        self.commands = tuple(commands)
        self.final = final
        self.model = model
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def step(self, body: Mapping[str, Any]) -> int:
        messages = body.get("messages") or ()
        return sum(1 for m in messages if isinstance(m, Mapping) and m.get("role") == "tool")

    def __call__(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self.requests.append(body)
        step = self.step(body)
        shell = _shell_tool(body)
        message: dict[str, Any]
        if step < len(self.commands) and shell is not None:
            name, argument, is_list = shell
            command = self.commands[step]
            value: object = ["bash", "-lc", command] if is_list else command
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{step}_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps({argument: value})},
                    }
                ],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": self.final}
            finish = "stop"
        return 200, {
            "id": "chatcmpl-" + uuid.uuid4().hex[:12],
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(body.get("model") or self.model),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


__all__ = ["ScriptedModel"]
