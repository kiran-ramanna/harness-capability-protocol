#!/usr/bin/env python3
"""Codex CLI command hook: every tool call is decided by the HCP decision service.

Codex runs this for ``PreToolUse`` and ``PostToolUse`` with the hook payload on stdin. It
posts ``{"harness": "codex", "event", "payload"}`` to ``$HCP_DECIDE_URL/v1/hook``.

Codex lets a call through when its hook crashes, times out, or exits with a code other
than 0 or 2, so this hook fails closed by hand: every failure it can see exits 2 (block),
and an internal deadline (``DEADLINE_S``) fires before the hook timeout the installer
configures. A deny exits 2 with the reason on stderr; before a call that withholds the
call, after it that withholds the result. Before a call, an allow exits 0, printing the
arguments only when the service rewrote them. After a call, an allow whose content the
service rewrote (a guard replaced it, a limit cut it) exits 2 with that content on stderr,
which Codex hands the model in place of the result; an unchanged allow exits 0.
``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen it; ``HCP_DECIDE_TOKEN``,
when set, is sent as a bearer token. Standard library only, so it runs under any Python 3.8+.

If Codex cannot start this process at all, it runs the call: there is no backstop for a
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
EVENTS = ("PreToolUse", "PostToolUse")


def _deadline() -> float:
    try:
        wanted = float(os.environ.get("HCP_DECIDE_TIMEOUT_S", ""))
    except ValueError:
        return DEADLINE_S
    return min(wanted, DEADLINE_S) if wanted > 0 else DEADLINE_S


def _block(reason: str) -> NoReturn:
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
    signal.signal(signal.SIGALRM, lambda *_: _block("DENIED: policy decision timed out"))
    signal.setitimer(signal.ITIMER_REAL, _deadline())
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not an object")
        event = argv[1] if len(argv) > 1 else payload.get("hook_event_name")
        if event not in EVENTS:
            raise ValueError("unknown hook event")
        url = os.environ.get("HCP_DECIDE_URL", "")
        if not url:
            raise KeyError("HCP_DECIDE_URL")
        reply = _post(url, {"harness": "codex", "event": event, "payload": payload})
        if not isinstance(reply, dict):
            raise ValueError("malformed policy reply")
    except Exception as error:  # noqa: BLE001 -- every failure blocks
        _block(f"DENIED: policy decision unavailable ({type(error).__name__})")
    if reply.get("decision") != "allow":
        reason = reply.get("reason")
        _block(reason if isinstance(reason, str) and reason else "DENIED by policy")
    if event == "PreToolUse":
        arguments = reply.get("arguments")
        if not isinstance(arguments, dict):
            _block("DENIED: policy allow without arguments")
        if reply.get("rewritten") is True:
            output = {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "updatedInput": arguments,
                }
            }
            sys.stdout.write(json.dumps(output) + "\n")
            sys.stdout.flush()
    elif reply.get("rewritten") is not False:
        content = reply.get("content")
        if reply.get("rewritten") is not True or not isinstance(content, str):
            _block("DENIED: malformed policy reply")
        _block(content)
    return 0


if __name__ == "__main__":
    try:
        code = main(sys.argv)
    except BaseException:  # noqa: BLE001 -- even an unexpected exit blocks
        code = 2
    sys.stdout.flush()
    os._exit(code)
