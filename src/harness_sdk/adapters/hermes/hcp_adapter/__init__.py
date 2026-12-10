"""Hermes Agent plugin: every tool call is decided by the HCP decision service.

``pre_tool_call`` posts the proposed call to ``$HCP_DECIDE_URL/v1/hook`` and returns a
block or the arguments to run with. ``post_tool_call`` and ``transform_tool_result``
report the call's result; the second replaces the result with what the service lets the
model see. Hermes ignores a hook that raises, so every hook here catches everything
itself and fails closed: no service, a timeout, or a malformed reply blocks the call (or
withholds its result). Hermes merges ``modify`` arguments into the originals and ignores an
empty set, so a rewrite that drops an original key, or is empty, blocks the call instead
([D-2]). ``pre_llm_call`` reports each turn's user message, which the service delivers to
the binding as ``before_model``. Hermes lets that hook neither block nor replace the
request, so it only observes: it ignores the reply and returns nothing, and the request the
model gets is unchanged. ``HCP_DECIDE_TIMEOUT_S`` may shorten the request timeout, never
lengthen it; ``HCP_DECIDE_TOKEN``, when set, is sent as a bearer token. Standard library
only; it runs inside Hermes's interpreter.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

HARNESS = "hermes"
REQUEST_TIMEOUT_S = 10
GENERIC_DENY = "DENIED by policy"
_RESULT_KEYS = ("tool_name", "tool_call_id", "args", "result", "status", "error_type")


def _timeout() -> float:
    try:
        wanted = float(os.environ.get("HCP_DECIDE_TIMEOUT_S", ""))
    except ValueError:
        return REQUEST_TIMEOUT_S
    return min(wanted, REQUEST_TIMEOUT_S) if wanted > 0 else REQUEST_TIMEOUT_S


def _headers() -> dict[str, str]:
    headers = {"content-type": "application/json"}
    token = os.environ.get("HCP_DECIDE_TOKEN", "")
    if token:
        headers["authorization"] = "Bearer " + token
    return headers


def _post(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = os.environ.get("HCP_DECIDE_URL", "")
    if not url:
        raise KeyError("HCP_DECIDE_URL")
    request = urllib.request.Request(
        url.rstrip("/") + "/v1/hook",
        data=json.dumps(
            {"harness": HARNESS, "event": event, "payload": payload}, default=str
        ).encode(),
        headers=_headers(),
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_timeout()) as response:
        reply = json.loads(response.read())
    if not isinstance(reply, dict) or reply.get("decision") not in ("allow", "deny"):
        raise ValueError("malformed policy reply")
    return reply


def _reason(reply: dict[str, Any]) -> str:
    reason = reply.get("reason")
    return reason if isinstance(reason, str) and reason else GENERIC_DENY


def pre_tool_call(
    tool_name: str | None = None,
    args: dict[str, Any] | None = None,
    tool_call_id: str | None = None,
    **_: Any,
) -> dict[str, Any]:
    try:
        reply = _post(
            "pre_tool_call", {"tool_name": tool_name, "tool_call_id": tool_call_id, "args": args}
        )
    except Exception as error:  # noqa: BLE001 -- every failure blocks
        return {
            "action": "block",
            "message": f"DENIED: policy decision unavailable ({type(error).__name__})",
        }
    if reply["decision"] != "allow":
        return {"action": "block", "message": _reason(reply)}
    arguments = reply.get("arguments")
    if not isinstance(arguments, dict):
        return {"action": "block", "message": "DENIED: policy allow without arguments"}
    if reply.get("rewritten") is True and (not arguments or not set(args or {}) <= set(arguments)):
        return {"action": "block", "message": GENERIC_DENY}
    return {"action": "modify", "args": arguments}


def _after(event: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    payload = {key: kwargs.get(key) for key in _RESULT_KEYS}
    payload["error_message"] = kwargs.get("error_message")
    try:
        return _post(event, payload)
    except Exception as error:  # noqa: BLE001 -- withhold the result
        return {
            "decision": "deny",
            "reason": f"DENIED: policy decision unavailable ({type(error).__name__})",
        }


def post_tool_call(**kwargs: Any) -> None:
    _after("post_tool_call", kwargs)


def transform_tool_result(**kwargs: Any) -> str | None:
    reply = _after("transform_tool_result", kwargs)
    if reply.get("decision") != "allow":
        return _reason(reply)
    content = reply.get("content")
    if isinstance(content, str):
        return content
    # Only an explicit "nothing changed" keeps Hermes's own result.
    return None if reply.get("rewritten") is False else GENERIC_DENY


def pre_llm_call(
    user_message: object = None,
    session_id: str | None = None,
    turn_id: str | None = None,
    is_first_turn: bool | None = None,
    **_: Any,
) -> None:
    payload = {
        "user_message": user_message,
        "session_id": session_id,
        "turn_id": turn_id,
        "is_first_turn": is_first_turn,
    }
    try:
        _post("pre_llm_call", payload)
    except Exception:  # noqa: BLE001, S110 -- observe-only: Hermes cannot block this hook
        pass


def register(ctx: Any) -> None:
    # Registered even without HCP_DECIDE_URL: then every call is blocked, not unchecked.
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("transform_tool_result", transform_tool_result)
    ctx.register_hook("pre_llm_call", pre_llm_call)
