"""mini-SWE-agent environment: every action is decided by the HCP decision service.

:class:`HcpEnvironment` is the stock ``LocalEnvironment`` with a decision around each
``execute``. It posts ``{"harness": "mini_swe_agent", "event", "payload": {tool,
tool_call_id, args, output}}`` to ``$HCP_DECIDE_URL/v1/hook``, once before
(``before_execute``) and once after (``after_execute``) the action runs.

mini-SWE-agent has no hook timeout, so the environment fails closed by hand: every
failure it can see, and a decision that does not arrive within ``DEADLINE_S``, keeps the
action from running (the model is handed the reason as the action's output). Before an
action, a deny skips it; an allow whose arguments the service rewrote runs the rewritten
command. After an action, a deny or a rewritten allow replaces the output the model sees.
The submit command (whose output starts with ``COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT``)
is decided after it runs too: a deny or a rewrite turns it into an ordinary output.
``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen it;
``HCP_DECIDE_TOKEN``, when set, is sent as a bearer token. Standard library and
``minisweagent`` only.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from typing import Any

from minisweagent.environments.local import (  # type: ignore[import-not-found,unused-ignore]
    LocalEnvironment,
)
from minisweagent.exceptions import Submitted  # type: ignore[import-not-found,unused-ignore]

DEADLINE_S = 20.0
BEFORE = "before_execute"
AFTER = "after_execute"
TOOL = "bash"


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
            body = {"harness": "mini_swe_agent", "event": event, "payload": payload}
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


def _reason(reply: dict[str, Any]) -> str:
    reason = reply.get("reason")
    return reason if isinstance(reason, str) and reason else "DENIED by policy"


def before(action: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The action to run (``None`` when it must not run) and, if not, the reason."""
    try:
        payload = {
            "tool": TOOL,
            "tool_call_id": action.get("tool_call_id", ""),
            "args": {"command": action["command"]},
        }
        reply = decide(BEFORE, payload)
        if reply.get("decision") != "allow":
            return None, _reason(reply)
        arguments = reply.get("arguments")
        if not isinstance(arguments, dict) or not isinstance(arguments.get("command"), str):
            return None, "DENIED: policy allow without a command"
        if reply.get("rewritten") is True:
            return {**action, "command": arguments["command"]}, ""
        return action, ""
    except Exception as error:  # noqa: BLE001 -- every failure keeps the action from running
        return None, f"DENIED: policy decision unavailable ({type(error).__name__})"


def after(action: dict[str, Any], output: str) -> str | None:
    """The text the model must see instead of the output, or ``None`` to keep it."""
    try:
        payload = {
            "tool": TOOL,
            "tool_call_id": action.get("tool_call_id", ""),
            "args": {"command": action["command"]},
            "output": output,
        }
        reply = decide(AFTER, payload)
        if reply.get("decision") != "allow":
            return _reason(reply)
        if reply.get("rewritten") is False:
            return None
        if reply.get("rewritten") is True and isinstance(reply.get("content"), str):
            return str(reply["content"])
        return "DENIED: malformed policy reply"
    except Exception as error:  # noqa: BLE001 -- every failure withholds the output
        return f"DENIED: policy decision unavailable ({type(error).__name__})"


def _blocked(text: str) -> dict[str, Any]:
    return {"output": text, "returncode": -1, "exception_info": ""}


class HcpEnvironment(LocalEnvironment):  # type: ignore[misc,unused-ignore]
    """``LocalEnvironment`` with a decision before and after each action."""

    def execute(
        self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None
    ) -> dict[str, Any]:
        run, reason = before(action)
        if run is None:
            return _blocked(reason)
        try:
            output: dict[str, Any] = super().execute(run, cwd, timeout=timeout)
        except Submitted as submitted:
            text = after(run, str(submitted.messages[0].get("content", "")))
            if text is None:
                raise
            return _blocked(text)
        text = after(run, str(output.get("output", "")))
        return output if text is None else {**output, "output": text}
