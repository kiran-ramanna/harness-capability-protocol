"""LangGraph tool-call wrapper: every tool call is decided by the HCP decision service.

:func:`hcp_wrap_tool_call` is a ``ToolNode`` ``wrap_tool_call`` wrapper. Around each call
it posts ``{"harness": "langgraph", "event", "payload": {name, id, args, content}}`` to
``$HCP_DECIDE_URL/v1/hook``, once before (``before_tool``) and once after
(``after_tool``) the call runs.

LangGraph has no wrapper timeout, so the wrapper fails closed by hand: every failure it
can see, and a decision that does not arrive within ``DEADLINE_S``, keeps the call from
running (the model is handed an error ``ToolMessage`` with the reason). Before a call, a
deny skips it; an allow whose arguments the service rewrote runs the rewritten call.
After a call, a deny or a rewritten allow replaces the result the model sees.
``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen it;
``HCP_DECIDE_TOKEN``, when set, is sent as a bearer token. Standard library and
``langchain_core`` only.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from collections.abc import Callable
from typing import Any

DEADLINE_S = 20.0
BEFORE = "before_tool"
AFTER = "after_tool"


def _deadline() -> float:
    try:
        wanted = float(os.environ.get("HCP_DECIDE_TIMEOUT_S", ""))
    except ValueError:
        return DEADLINE_S
    return min(wanted, DEADLINE_S) if wanted > 0 else DEADLINE_S


def _post(url: str, body: dict[str, Any], timeout: float) -> object:
    headers = {"content-type": "application/json"}
    token = os.environ.get("HCP_DECIDE_TOKEN", "")
    if token:
        headers["authorization"] = "Bearer " + token
    request = urllib.request.Request(
        url.rstrip("/") + "/v1/hook",
        data=json.dumps(body, default=str).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def decide(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The service's reply, or a deny when it cannot be had within the deadline."""
    url = os.environ.get("HCP_DECIDE_URL", "")
    if not url:
        return {"decision": "deny", "reason": "DENIED: policy decision unavailable (no URL)"}
    deadline = _deadline()
    box: dict[str, object] = {}

    def run() -> None:
        try:
            body = {"harness": "langgraph", "event": event, "payload": payload}
            box["reply"] = _post(url, body, deadline)
        except Exception as error:  # noqa: BLE001 -- every failure denies
            box["error"] = error

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        return {"decision": "deny", "reason": "DENIED: policy decision timed out"}
    reply = box.get("reply")
    if not isinstance(reply, dict):
        kind = type(box.get("error")).__name__ if "error" in box else "malformed reply"
        return {"decision": "deny", "reason": f"DENIED: policy decision unavailable ({kind})"}
    return reply


def message_text(content: object) -> str:
    """A ``ToolMessage`` content (a string or content blocks) as text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block if isinstance(block, str) else str(block.get("text", ""))
            for block in content
            if isinstance(block, str | dict)
        )
    return "" if content is None else str(content)


def _reason(reply: dict[str, Any]) -> str:
    reason = reply.get("reason")
    return reason if isinstance(reason, str) and reason else "DENIED by policy"


def before(call: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The call to run (``None`` when it must not run) and, if not, the reason."""
    try:
        payload = {"name": call["name"], "id": call["id"], "args": call["args"]}
        reply = decide(BEFORE, payload)
        if reply.get("decision") != "allow":
            return None, _reason(reply)
        arguments = reply.get("arguments")
        if not isinstance(arguments, dict):
            return None, "DENIED: policy allow without arguments"
        if reply.get("rewritten") is True:
            return {**call, "args": arguments}, ""
        return call, ""
    except Exception as error:  # noqa: BLE001 -- every failure keeps the call from running
        return None, f"DENIED: policy decision unavailable ({type(error).__name__})"


def after(call: dict[str, Any], content: object) -> str | None:
    """The text the model must see instead of the result, or ``None`` to keep it."""
    try:
        payload = {
            "name": call["name"],
            "id": call["id"],
            "args": call["args"],
            "content": message_text(content),
        }
        reply = decide(AFTER, payload)
        if reply.get("decision") != "allow":
            return _reason(reply)
        if reply.get("rewritten") is False:
            return None
        if reply.get("rewritten") is True and isinstance(reply.get("content"), str):
            return str(reply["content"])
        return "DENIED: malformed policy reply"
    except Exception as error:  # noqa: BLE001 -- every failure withholds the result
        return f"DENIED: policy decision unavailable ({type(error).__name__})"


def hcp_wrap_tool_call(request: Any, execute: Callable[[Any], Any]) -> Any:
    """The ``ToolNode`` wrapper: decide, run (maybe rewritten), decide again."""
    from langchain_core.messages import ToolMessage  # type: ignore[import-not-found,unused-ignore]

    call = request.tool_call
    run, reason = before(call)
    if run is None:
        return ToolMessage(
            content=reason, name=call["name"], tool_call_id=call["id"], status="error"
        )
    result = execute(request.override(tool_call=run) if run is not call else request)
    if not isinstance(result, ToolMessage):
        replaced: str | None = "DENIED: the tool returned no tool message"
    else:
        replaced = after(run, result.content)
    if replaced is None:
        return result
    return ToolMessage(content=replaced, name=call["name"], tool_call_id=call["id"], status="error")
