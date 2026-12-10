"""The fail-closed client side of the decision service, for adapters written in Python.

:func:`decide` posts one hook payload and returns a reply that is always well formed:
anything other than a clean, well-formed allow (the service down, a timeout, an HTTP
error, a body that is not JSON, an allow without arguments, an after-call allow without
a boolean ``rewritten`` flag, or one flagged rewritten without content) comes back as a
deny ([F-6]). When ``rewritten`` is true after a call, the adapter must hand the model
``content`` in place of the harness's own result. The shipped Python hooks follow the
same rules without importing this module, so that they run in a harness's own interpreter
with nothing else installed.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Mapping
from typing import Literal

#: The environment variable every adapter reads the service's base URL from.
URL_ENV = "HCP_DECIDE_URL"

#: The environment variable holding the service's bearer token, when it has one.
TOKEN_ENV = "HCP_DECIDE_TOKEN"

#: Default per-request deadline, in seconds.
DEFAULT_TIMEOUT_S = 10.0


def denial(reason: str) -> dict[str, object]:
    return {"decision": "deny", "reason": reason}


def check_reply(reply: object, phase: Literal["before", "after"]) -> dict[str, object]:
    """The reply if it is a well-formed allow or deny for ``phase``, else a deny."""
    if not isinstance(reply, Mapping):
        return denial("DENIED: malformed policy reply")
    decision = reply.get("decision")
    if decision == "deny":
        reason = reply.get("reason")
        return denial(reason if isinstance(reason, str) and reason else "DENIED by policy")
    if decision != "allow":
        return denial("DENIED: malformed policy reply")
    if phase == "before":
        arguments = reply.get("arguments")
        if not isinstance(arguments, Mapping):
            return denial("DENIED: policy allow without arguments")
        return {
            "decision": "allow",
            "arguments": dict(arguments),
            "rewritten": reply.get("rewritten") is True,
        }
    content = reply.get("content")
    rewritten = reply.get("rewritten")
    if content is not None and not isinstance(content, str):
        return denial("DENIED: malformed policy reply")
    if not isinstance(rewritten, bool) or (rewritten and content is None):
        return denial("DENIED: malformed policy reply")
    return {"decision": "allow", "content": content, "rewritten": rewritten}


def decide(
    url: str,
    harness: str,
    event: str,
    payload: Mapping[str, object],
    *,
    phase: Literal["before", "after"] = "before",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    token: str | None = None,
) -> dict[str, object]:
    """Post one hook to ``url`` (the service base URL) and return a checked reply.

    ``token`` (default ``$HCP_DECIDE_TOKEN``) is sent as a bearer token when non-empty.
    """
    token = os.environ.get(TOKEN_ENV, "") if token is None else token
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    try:
        if not url:
            raise ValueError(f"{URL_ENV} is not set")
        body = json.dumps({"harness": harness, "event": event, "payload": payload}, default=str)
        request = urllib.request.Request(
            url.rstrip("/") + "/v1/hook",
            data=body.encode(),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            reply = json.loads(response.read())
    except Exception as error:  # noqa: BLE001 -- every failure is a deny
        return denial(f"DENIED: policy decision unavailable ({type(error).__name__})")
    return check_reply(reply, phase)


__all__ = ["DEFAULT_TIMEOUT_S", "TOKEN_ENV", "URL_ENV", "check_reply", "decide", "denial"]
