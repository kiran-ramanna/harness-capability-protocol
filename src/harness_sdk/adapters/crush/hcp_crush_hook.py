#!/usr/bin/env python3
"""Crush command hook: every tool call is decided by the HCP decision service.

Crush runs this for ``PreToolUse``, ``PostToolUse`` and ``PostToolUseFailure`` (the event
is the first argument) with the hook payload on stdin. It posts ``{"harness": "crush",
"event", "payload"}`` to ``$HCP_DECIDE_URL/v1/hook``.

``crush run`` approves every permission request itself, and Crush treats a hook that
crashes, times out or exits with a code other than 0, 2 or 49 as "no opinion", so the
call runs. This hook therefore fails closed by hand, with an internal deadline
(``DEADLINE_S``) that fires before the hook timeout the installer configures; every
failure it can see is a deny.

- ``PreToolUse``: a deny exits 2 with the reason on stderr (the call does not run). An
  allow prints ``{"decision": "allow"}``, with ``updated_input`` when the service rewrote
  the arguments. Crush merges ``updated_input`` into the call's input key by key, so a
  rewrite that drops a key cannot be expressed and is blocked.
- ``PostToolUse``: a deny prints the reason as ``updated_output`` (the model sees it in
  place of the result); a rewritten allow prints the new content as ``updated_output``
  (an empty content is sent as :data:`EMPTY_OUTPUT`, since Crush ignores an empty one).
- ``PostToolUseFailure``: Crush cannot replace a failed call's result, so a deny prints
  ``{"decision": "deny", "reason": ...}``, which Crush appends to it as feedback.

``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen it;
``HCP_DECIDE_TOKEN``, when set, is sent as a bearer token. Standard library only.

Crush fires no tool hook inside a subagent: only the outer call to a delegation tool
(:data:`DELEGATION_TOOLS`) is hooked, and every tool call the subagent makes runs
undecided. ``PreToolUse`` therefore blocks every delegation tool with
:data:`DELEGATION_REASON`, without asking the service.

If Crush cannot start this process at all, it runs the call: there is no backstop for a
hook that never runs.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import urllib.request
from typing import Any, NoReturn

DEADLINE_S = 20
REQUEST_TIMEOUT_S = 15
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
EMPTY_OUTPUT = "(empty result)"
#: Crush 0.102.0 tools that start or drive a subagent, whose own tool calls fire no hook.
DELEGATION_TOOLS = frozenset(
    {"agent", "agent_dispatch", "agent_send", "agent_status", "agent_stop", "agentic_fetch"}
)
DELEGATION_REASON = (
    "DENIED: subagent tool calls are not hooked by Crush 0.102.0; denied by the HCP adapter"
)


def _deadline() -> float:
    try:
        wanted = float(os.environ.get("HCP_DECIDE_TIMEOUT_S", ""))
    except ValueError:
        return DEADLINE_S
    return min(wanted, DEADLINE_S) if wanted > 0 else DEADLINE_S


def _emit(obj: dict[str, Any], code: int = 0) -> NoReturn:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()
    os._exit(code)


def _block(event: str, reason: str) -> NoReturn:
    """Withhold the call (before it) or its result (after it)."""
    reason = reason or "DENIED by policy"
    if event == "PostToolUse":
        _emit({"updated_output": reason})
    if event == "PostToolUseFailure":
        _emit({"decision": "deny", "reason": reason})
    sys.stderr.write(reason + "\n")
    sys.stderr.flush()
    os._exit(2)


def _headers() -> dict[str, str]:
    headers = {"content-type": "application/json"}
    token = os.environ.get("HCP_DECIDE_TOKEN", "")
    if token:
        headers["authorization"] = "Bearer " + token
    return headers


def _post(url: str, body: dict[str, Any]) -> object:
    request = urllib.request.Request(
        url.rstrip("/") + "/v1/hook",
        data=json.dumps(body, default=str).encode(),
        headers=_headers(),
        method="POST",
    )
    timeout = min(REQUEST_TIMEOUT_S, _deadline())
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def main(argv: list[str]) -> int:
    event = argv[1] if len(argv) > 1 and argv[1] in EVENTS else "PreToolUse"
    signal.signal(signal.SIGALRM, lambda *_: _block(event, "DENIED: policy decision timed out"))
    signal.setitimer(signal.ITIMER_REAL, _deadline())
    try:
        if len(argv) < 2 or argv[1] not in EVENTS:
            raise ValueError("unknown hook event")
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not an object")
        if event == "PreToolUse" and payload.get("tool_name") in DELEGATION_TOOLS:
            _block(event, DELEGATION_REASON)
        url = os.environ.get("HCP_DECIDE_URL", "")
        if not url:
            raise KeyError("HCP_DECIDE_URL")
        reply = _post(url, {"harness": "crush", "event": event, "payload": payload})
        if not isinstance(reply, dict):
            raise ValueError("malformed policy reply")
    except Exception as error:  # noqa: BLE001 -- every failure blocks
        _block(event, f"DENIED: policy decision unavailable ({type(error).__name__})")
    if reply.get("decision") != "allow":
        reason = reply.get("reason")
        _block(event, reason if isinstance(reason, str) else "")
    if event == "PreToolUse":
        arguments = reply.get("arguments")
        if not isinstance(arguments, dict):
            _block(event, "DENIED: policy allow without arguments")
        out: dict[str, Any] = {"decision": "allow"}
        if reply.get("rewritten") is True:
            original = payload.get("tool_input")
            if not isinstance(original, dict) or not original.keys() <= arguments.keys():
                _block(event, "DENIED: a rewrite Crush would merge into the original arguments")
            out["updated_input"] = arguments
        _emit(out)
    if reply.get("rewritten") is not False:
        content = reply.get("content")
        if reply.get("rewritten") is not True or not isinstance(content, str):
            _block(event, "DENIED: malformed policy reply")
        if event == "PostToolUseFailure":
            _block(event, content)
        _emit({"updated_output": content or EMPTY_OUTPUT})
    return 0


if __name__ == "__main__":
    try:
        code = main(sys.argv)
    except BaseException:  # noqa: BLE001 -- even an unexpected exit blocks
        code = 2
    sys.stdout.flush()
    os._exit(code)
