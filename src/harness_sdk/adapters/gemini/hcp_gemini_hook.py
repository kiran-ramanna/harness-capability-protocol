#!/usr/bin/env python3
"""Gemini CLI command hook: every tool call is decided by the HCP decision service.

Gemini CLI runs this for ``BeforeTool`` and ``AfterTool`` with the hook payload on stdin.
It posts ``{"harness": "gemini", "event", "payload"}`` to ``$HCP_DECIDE_URL/v1/hook``.

The payload carries no tool-call id, so the hook adds one, ``tool_call_id``: before a
call it takes the oldest call in the session transcript (``transcript_path``, already
written when the hook runs) with the same tool name and arguments that no earlier hook
claimed, and strips Gemini's ``<tool>__`` prefix, leaving the id the model sent. After the
call it finds that id again from the name and the arguments the call ran with. Claimed and
running ids live in a per-session state file under ``$HCP_GEMINI_STATE_DIR``, locked.

Gemini CLI lets a call through when its hook crashes, times out, or exits with a code
other than 0 or 2, so this hook fails closed by hand: every failure it can see, including
a call it cannot identify, exits 2 (block) with the reason on stderr, and an internal
deadline (``DEADLINE_S``) fires before the hook timeout the installer configures. Before
a call, a deny withholds the call; an allow exits 0, printing ``tool_input`` only when the
service rewrote the arguments. After a call, a deny or an allow whose content the service
rewrote exits 2 with that content on stderr, which Gemini CLI hands the model in place of
the result, as the function response ``{"error": "<content>"}`` (the "Tool result blocked:"
prefix is only in the display text); an unchanged allow exits 0.
``HCP_DECIDE_TIMEOUT_S`` may shorten the deadline, never lengthen it; ``HCP_DECIDE_TOKEN``,
when set, is sent as a bearer token. Standard library only.

If Gemini CLI cannot start this process at all, it runs the call: there is no backstop for
a hook that never runs.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import sys
import urllib.request
from pathlib import Path
from typing import Any, NoReturn

DEADLINE_S = 20
REQUEST_TIMEOUT_S = 15
EVENTS = ("BeforeTool", "AfterTool")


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


def _key(tool: str, arguments: object) -> str:
    return tool + "\x00" + json.dumps(arguments, sort_keys=True, separators=(",", ":"))


def transcript_calls(path: Path) -> list[tuple[str, str, object]]:
    """``(id, name, args)`` of every tool call in a Gemini CLI transcript, oldest first."""
    calls: dict[str, tuple[str, object]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("type") != "gemini":
            continue
        for call in record.get("toolCalls") or ():
            if isinstance(call, dict) and isinstance(call.get("id"), str):
                calls.setdefault(call["id"], (str(call.get("name")), call.get("args")))
    return [(cid, name, args) for cid, (name, args) in calls.items()]


def model_id(call_id: str, tool: str) -> str:
    """The id the model sent: Gemini CLI records it as ``<tool>__<id>``."""
    prefix = tool + "__"
    return call_id[len(prefix) :] if call_id.startswith(prefix) else call_id


class State:
    """A per-session JSON file of claimed and running call ids, held under a lock."""

    def __init__(self, directory: Path, session: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        name = hashlib.sha256(session.encode()).hexdigest()[:32]
        self.path = directory / f"{name}.json"
        self._fd = os.open(directory / f"{name}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(self._fd, fcntl.LOCK_EX)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        claimed = data.get("claimed") if isinstance(data, dict) else None
        running = data.get("running") if isinstance(data, dict) else None
        self.claimed: list[str] = list(claimed) if isinstance(claimed, list) else []
        self.running: dict[str, list[str]] = dict(running) if isinstance(running, dict) else {}

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"claimed": self.claimed, "running": self.running}))
        os.replace(tmp, self.path)

    def close(self) -> None:
        fcntl.flock(self._fd, fcntl.LOCK_UN)
        os.close(self._fd)


def _state(payload: dict[str, Any]) -> State:
    directory = os.environ.get("HCP_GEMINI_STATE_DIR") or str(
        Path(str(payload["transcript_path"])).parent / "hcp-state"
    )
    return State(Path(directory), str(payload.get("session_id") or "session"))


def claim(state: State, transcript: Path, tool: str, arguments: object) -> str:
    """Claim the oldest unclaimed transcript call to ``tool`` with ``arguments``."""
    for call_id, name, args in transcript_calls(transcript):
        if name == tool and args == arguments and call_id not in state.claimed:
            state.claimed.append(call_id)
            return call_id
    raise LookupError("no unclaimed call in the transcript matches the hook payload")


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
        tool = payload.get("tool_name")
        if not isinstance(tool, str):
            raise ValueError("hook payload has no tool_name")
        arguments = payload.get("tool_input")
        state = _state(payload)
        try:
            if event == "BeforeTool":
                call_id = claim(state, Path(str(payload["transcript_path"])), tool, arguments)
            else:
                ids = state.running.get(_key(tool, arguments)) or []
                if not ids:
                    raise LookupError("no running call matches the hook payload")
                call_id = ids.pop(0)
                if not ids:
                    del state.running[_key(tool, arguments)]
            state.save()
        finally:
            state.close()
        body = {**payload, "tool_call_id": model_id(call_id, tool)}
        reply = _post(url, {"harness": "gemini", "event": event, "payload": body})
        if not isinstance(reply, dict):
            raise ValueError("malformed policy reply")
    except Exception as error:  # noqa: BLE001 -- every failure blocks
        _block(f"DENIED: policy decision unavailable ({type(error).__name__})")
    if reply.get("decision") != "allow":
        reason = reply.get("reason")
        _block(reason if isinstance(reason, str) and reason else "DENIED by policy")
    if event == "BeforeTool":
        final = reply.get("arguments")
        if not isinstance(final, dict):
            _block("DENIED: policy allow without arguments")
        try:
            state = _state(payload)
            try:
                state.running.setdefault(_key(tool, final), []).append(call_id)
                state.save()
            finally:
                state.close()
        except Exception as error:  # noqa: BLE001 -- an unrecorded call cannot be decided after
            _block(f"DENIED: call state unavailable ({type(error).__name__})")
        output: dict[str, Any] = {}
        if reply.get("rewritten") is True:
            output = {"hookSpecificOutput": {"hookEventName": "BeforeTool", "tool_input": final}}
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
