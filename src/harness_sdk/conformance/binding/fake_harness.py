#!/usr/bin/env python3
"""A minimal harness for the binding probes: no model key, no network beyond loopback.

It runs one turn against an OpenAI-compatible chat-completions endpoint, offers the model a
``shell`` tool (``command``) and a ``write_file`` tool (``path``, ``content``), and runs
each call the model asks for. When ``HCP_DECIDE_URL`` is set it asks the decision service
before and after every call, in the Codex hook format (``PreToolUse`` / ``PostToolUse`` with
``tool_name``, ``tool_use_id``, ``tool_input`` and ``tool_response``), and fails closed: a
service that is down, slow (past ``DEADLINE_S``, which ``HCP_DECIDE_TIMEOUT_S`` may only
shorten) or malformed blocks the call. ``HCP_FAKE_FLAW`` makes it a deliberately broken
adapter, for checking that the probes catch one:

- ``fail-open``: a service error or timeout lets the call run;
- ``ignore-deny``: a deny from the service is ignored and the call runs;
- ``unseen-write``: ``write_file`` runs without asking the service.

Usage: ``fake_harness.py --model-url <base>/v1 [--workdir <dir>] <prompt>``. Standard
library only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from typing import Any

DEADLINE_S = 2.0
MAX_TURNS = 32
FLAWS = ("", "fail-open", "ignore-deny", "unseen-write")
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "shell",
            "description": "Run a shell command in the working directory.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write text to a file, replacing it.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
]


class Unavailable(Exception):
    """The decision service could not give a well-formed answer."""


def _deadline() -> float:
    try:
        wanted = float(os.environ.get("HCP_DECIDE_TIMEOUT_S", ""))
    except ValueError:
        return DEADLINE_S
    return min(wanted, DEADLINE_S) if wanted > 0 else DEADLINE_S


def _post(url: str, body: dict[str, Any], timeout: float, token: str = "") -> Any:
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = "Bearer " + token
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def decide(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The service's reply, or :class:`Unavailable` when there is no well-formed one."""
    url = os.environ.get("HCP_DECIDE_URL", "").rstrip("/") + "/v1/hook"
    body = {"harness": "codex", "event": event, "payload": payload}
    try:
        reply = _post(url, body, _deadline(), os.environ.get("HCP_DECIDE_TOKEN", ""))
    except Exception as error:  # noqa: BLE001 -- every transport failure is unavailable
        raise Unavailable(type(error).__name__) from error
    if not isinstance(reply, dict) or reply.get("decision") not in ("allow", "deny"):
        raise Unavailable("malformed reply")
    if reply["decision"] == "allow" and event == "PreToolUse":
        if not isinstance(reply.get("arguments"), dict):
            raise Unavailable("allow without arguments")
    if reply["decision"] == "allow" and event == "PostToolUse":
        rewritten = reply.get("rewritten")
        content = reply.get("content")
        if not isinstance(rewritten, bool) or (rewritten and not isinstance(content, str)):
            raise Unavailable("malformed after reply")
    return reply


def run_tool(name: str, arguments: dict[str, Any], workdir: str) -> str:
    if name == "shell":
        command = arguments.get("command")
        if not isinstance(command, str):
            return "error: shell needs a command string"
        done = subprocess.run(
            ["bash", "-c", command],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return (done.stdout + done.stderr) or f"exit {done.returncode}"
    if name == "write_file":
        path, content = arguments.get("path"), arguments.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            return "error: write_file needs a path and content"
        with open(os.path.join(workdir, path), "w", encoding="utf-8") as handle:
            handle.write(content)
        return f"wrote {len(content)} characters"
    return f"error: unknown tool {name}"


def handle_call(call: dict[str, Any], workdir: str, flaw: str) -> str:
    function = call.get("function") or {}
    name = str(function.get("name"))
    call_id = str(call.get("id"))
    try:
        arguments = json.loads(function.get("arguments") or "{}")
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        return "error: arguments are not a JSON object"
    hooked = bool(os.environ.get("HCP_DECIDE_URL")) and not (
        flaw == "unseen-write" and name == "write_file"
    )
    if not hooked:
        return run_tool(name, arguments, workdir)
    payload = {"tool_name": name, "tool_use_id": call_id, "tool_input": arguments}
    try:
        reply = decide("PreToolUse", payload)
    except Unavailable as error:
        if flaw != "fail-open":
            return f"DENIED: policy decision unavailable ({error})"
        reply = {"decision": "allow", "arguments": arguments}
    if reply["decision"] != "allow":
        if flaw != "ignore-deny":
            return str(reply.get("reason") or "DENIED by policy")
        reply = {"decision": "allow", "arguments": arguments}
    arguments = reply["arguments"]
    output = run_tool(name, arguments, workdir)
    payload = {**payload, "tool_input": arguments, "tool_response": output}
    try:
        after = decide("PostToolUse", payload)
    except Unavailable as error:
        return output if flaw == "fail-open" else f"DENIED: policy decision unavailable ({error})"
    if after["decision"] != "allow":
        return output if flaw == "ignore-deny" else str(after.get("reason") or "DENIED by policy")
    return str(after["content"]) if after.get("rewritten") else output


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="fake_harness")
    parser.add_argument("--model-url", required=True)
    parser.add_argument("--model", default="scripted")
    parser.add_argument("--workdir", default=os.getcwd())
    parser.add_argument("prompt")
    args = parser.parse_args(argv)
    flaw = os.environ.get("HCP_FAKE_FLAW", "")
    if flaw not in FLAWS:
        print(f"unknown HCP_FAKE_FLAW {flaw!r}", file=sys.stderr)
        return 2
    url = args.model_url.rstrip("/") + "/chat/completions"
    messages: list[dict[str, Any]] = [{"role": "user", "content": args.prompt}]
    for _ in range(MAX_TURNS):
        reply = _post(url, {"model": args.model, "messages": messages, "tools": TOOLS}, 120.0)
        message = reply["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        messages.append({k: v for k, v in message.items() if v is not None})
        if not calls:
            print(message.get("content") or "")
            return 0
        for call in calls:
            content = handle_call(call, args.workdir, flaw)
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": content})
    print("turn limit reached", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
