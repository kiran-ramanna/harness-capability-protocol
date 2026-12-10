"""Strands Agents hook provider: every tool call is decided by the HCP decision service.

:class:`HcpHooks` registers callbacks for ``BeforeToolCallEvent`` and
``AfterToolCallEvent`` (it imports ``strands`` only when registered). Each posts
``{"harness": "strands", "event", "payload": {tool, toolUseId, input, result}}`` to
``$HCP_DECIDE_URL/v1/hook``.

Strands runs the hook in process and lets an exception from it propagate, so the hook
fails closed by hand: every failure it can see, and a decision that does not arrive within
``DEADLINE_S``, cancels the call (``cancel_tool``; Strands hands the model the reason as an
error result). Before a call, a deny cancels it; an allow whose arguments the service
rewrote replaces ``tool_use``. After a call, a deny or a rewritten allow replaces the
result the model sees. ``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen
it; ``HCP_DECIDE_TOKEN``, when set, is sent as a bearer token. Standard library and
``strands`` only.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from typing import Any

DEADLINE_S = 20.0
BEFORE = "BeforeToolCall"
AFTER = "AfterToolCall"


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
            body = {"harness": "strands", "event": event, "payload": payload}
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


def result_text(result: object) -> str:
    """A Strands tool result's content as text."""
    if not isinstance(result, dict):
        return "" if result is None else str(result)
    texts = []
    for block in result.get("content") or ():
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif isinstance(block, dict) and "json" in block:
            texts.append(json.dumps(block["json"], default=str))
    return "\n".join(texts)


def _reason(reply: dict[str, Any]) -> str:
    reason = reply.get("reason")
    return reason if isinstance(reason, str) and reason else "DENIED by policy"


class HcpHooks:
    """Decide every tool call before and after it runs (a Strands ``HookProvider``)."""

    def register_hooks(self, registry: Any, **kwargs: Any) -> None:
        from strands.hooks import (  # type: ignore[import-not-found,unused-ignore]
            AfterToolCallEvent,
            BeforeToolCallEvent,
        )

        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def before(self, event: Any) -> None:
        try:
            use = event.tool_use
            payload = {"tool": use["name"], "toolUseId": use["toolUseId"], "input": use["input"]}
            reply = decide(BEFORE, payload)
            if reply.get("decision") != "allow":
                event.cancel_tool = _reason(reply)
                return
            arguments = reply.get("arguments")
            if not isinstance(arguments, dict):
                event.cancel_tool = "DENIED: policy allow without arguments"
            elif reply.get("rewritten") is True:
                event.tool_use = {**use, "input": arguments}
        except Exception as error:  # noqa: BLE001 -- every failure cancels the call
            event.cancel_tool = f"DENIED: policy decision unavailable ({type(error).__name__})"

    def after(self, event: Any) -> None:
        if event.cancel_message is not None:
            return  # the call did not run
        use = event.tool_use
        try:
            payload = {
                "tool": use["name"],
                "toolUseId": use["toolUseId"],
                "input": use["input"],
                "result": result_text(event.result),
            }
            reply = decide(AFTER, payload)
            if reply.get("decision") != "allow":
                text: str | None = _reason(reply)
            elif reply.get("rewritten") is False:
                text = None
            elif reply.get("rewritten") is True and isinstance(reply.get("content"), str):
                text = reply["content"]
            else:
                text = "DENIED: malformed policy reply"
        except Exception as error:  # noqa: BLE001 -- every failure withholds the result
            text = f"DENIED: policy decision unavailable ({type(error).__name__})"
        if text is not None:
            event.result = {
                "toolUseId": str(use.get("toolUseId")),
                "status": "error",
                "content": [{"text": text}],
            }
