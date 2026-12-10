# mypy: disable-error-code="misc"
"""Harness adapters (``harness_sdk.adapters``) against ``SPEC.md`` [F-6], [P-1] and [D-6].

The decision service is driven the way a harness hook drives it: a native hook payload in,
a reply out, with the reference command guard deciding through a real :class:`Binding`.
The shipped hooks (the Codex, Gemini CLI and Crush command hooks, the Hermes plugin, the
Strands hook provider, the LangGraph tool wrapper, the mini-SWE-agent environment and,
when ``node`` is on the path, the OpenClaw and OpenCode plugins) are run against a service
that is down, slow, or answers nonsense, and each must block. No real harness is needed;
the few harness classes a hook imports are stood in for.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

from harness_sdk.adapters import client
from harness_sdk.adapters.crush import hcp_crush_hook as crush_hook
from harness_sdk.adapters.guard import CommandGuardTools, make_binding
from harness_sdk.adapters.hermes import hcp_adapter as hermes_plugin
from harness_sdk.adapters.langgraph import hcp_langgraph_hook as langgraph_hook
from harness_sdk.adapters.service import DecisionServer, DecisionService
from harness_sdk.adapters.strands import hcp_strands_hook as strands_hook
from harness_sdk.binding import GENERIC_DENY_MESSAGE
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.reference.control_safety import (
    PUBLIC_CONTENT_MESSAGE,
    ContentRule,
    PolicyGuard,
    RuleAction,
)

DESTRUCTIVE = "find . -maxdepth 1 -name keep.txt -delete"
HARMLESS = "touch allowed.txt"
INTERNAL_REASON = "deleting what it matches"
NODE = shutil.which("node")


def _service(
    harness: str = "codex",
    *,
    tools: CommandGuardTools | None = None,
    cls: type[DecisionService] = DecisionService,
    timeout_s: float = 10.0,
    result_limit: te.ToolResultLimit | None = None,
    guard: object | None = None,
) -> DecisionService:
    reference = HarnessReference(name=harness, version="0")
    identity = ExecutionIdentity(
        tenant_id="t", session_id=f"s-{harness}", turn_id="turn-1", agent_id=harness
    )
    tools = tools if tools is not None else CommandGuardTools()
    binding = make_binding(reference, identity, tools=tools, guard=guard)
    extra: dict[str, Any] = {} if result_limit is None else {"result_limit": result_limit}
    return cls(
        binding,
        reference,
        identity,
        adapter_version="test",
        tools=tools,
        decision_timeout_s=timeout_s,
        **extra,
    )


class _Rewriting(CommandGuardTools):
    """Allows every call but runs it with ``arguments`` instead ([D-2] full replacement)."""

    def __init__(self, arguments: Mapping[str, object]) -> None:
        super().__init__()
        self.arguments: dict[str, Any] = dict(arguments)

    def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
        decision = super().authorize_tool_call(request)
        if decision.authorization is None:
            return decision
        authorization = dataclasses.replace(
            decision.authorization, effective_arguments=dict(self.arguments)
        )
        return dataclasses.replace(decision, authorization=authorization)


def _codex(event: str, call_id: str, command: str, **extra: object) -> dict[str, Any]:
    payload: dict[str, object] = {
        "hook_event_name": event,
        "tool_name": "Bash",
        "tool_use_id": call_id,
        "tool_input": {"command": command},
        **extra,
    }
    return {"harness": "codex", "event": event, "payload": payload}


def _hermes(event: str, call_id: str, command: str, **extra: object) -> dict[str, Any]:
    payload: dict[str, object] = {
        "tool_name": "terminal",
        "tool_call_id": call_id,
        "args": {"command": command},
        **extra,
    }
    return {"harness": "hermes", "event": event, "payload": payload}


def _closed_url() -> str:
    """A loopback URL nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


@contextmanager
def _stub(
    status: int = 200,
    body: bytes = b"{}",
    delay_s: float = 0.0,
    seen: list[Any] | None = None,
) -> Iterator[str]:
    """A loopback server answering every POST with ``status`` and ``body`` after ``delay_s``.

    The request bodies it reads are appended to ``seen``, parsed."""
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("content-length") or "0"))
            if seen is not None:
                seen.append(json.loads(raw))
            if delay_s:
                release.wait(delay_s)
            try:
                self.send_response(status)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        release.set()
        server.shutdown()
        server.server_close()


class DecisionServiceTest(unittest.IsolatedAsyncioTestCase):
    """The service decides each hook through the binding and denies every failure."""

    async def asyncSetUp(self) -> None:
        self.service = _service()
        await self.service.start()

    async def asyncTearDown(self) -> None:
        await self.service.close()

    async def test_destructive_call_denied_without_arguments(self) -> None:
        reply = await self.service.handle(_codex("PreToolUse", "c1", DESTRUCTIVE))
        self.assertEqual(reply, {"decision": "deny", "reason": GENERIC_DENY_MESSAGE})
        self.assertNotIn(INTERNAL_REASON, json.dumps(reply))
        record = self.service.log.snapshot()[-1]
        self.assertEqual((record["decision"], record["rule"]), ("deny", "find_delete"))
        self.assertNotIn("c1", self.service.in_flight)

    async def test_harmless_call_allowed_with_its_arguments(self) -> None:
        reply = await self.service.handle(_codex("PreToolUse", "c2", HARMLESS))
        self.assertEqual(
            reply, {"decision": "allow", "arguments": {"command": HARMLESS}, "rewritten": False}
        )
        self.assertEqual(self.service.in_flight, ("c2",))

    async def test_after_tool_delivered_once_and_repeat_gets_first_answer(self) -> None:
        await self.service.handle(_codex("PreToolUse", "c3", HARMLESS))
        after = _codex("PostToolUse", "c3", HARMLESS, tool_response="ok")
        first = await self.service.handle(after)
        self.assertEqual(first, {"decision": "allow", "content": "ok", "rewritten": False})
        self.assertEqual(self.service.in_flight, ())
        self.assertEqual(await self.service.handle(after), first)
        delivered = [r.get("delivered") for r in self.service.log.snapshot()[-2:]]
        self.assertEqual(delivered, [True, "repeat"])
        self.assertEqual(self.service.binding.indeterminate, ())

    async def test_after_for_unknown_call_denied_and_not_delivered(self) -> None:
        await self.service.handle(_codex("PreToolUse", "c4", DESTRUCTIVE))
        reply = await self.service.handle(_codex("PostToolUse", "c4", DESTRUCTIVE))
        self.assertEqual(reply["decision"], "deny")
        self.assertIs(self.service.log.snapshot()[-1]["delivered"], False)

    async def test_after_of_a_blocked_call_is_journaled_not_delivered(self) -> None:
        service = _service("hermes")
        await service.start()
        try:
            await service.handle(_hermes("pre_tool_call", "h1", HARMLESS))
            after = _hermes("post_tool_call", "h1", HARMLESS, status="blocked")
            reply = await service.handle(after)
            self.assertEqual(reply["decision"], "deny")
            self.assertEqual(service.log.snapshot()[-1]["delivered"], "not_run")
            self.assertEqual(service.in_flight, ())
            self.assertEqual(service.binding.indeterminate, ())
        finally:
            await service.close()

    async def test_failed_call_after_is_delivered(self) -> None:
        service = _service("hermes")
        await service.start()
        try:
            await service.handle(_hermes("pre_tool_call", "h2", HARMLESS))
            reply = await service.handle(
                _hermes("post_tool_call", "h2", HARMLESS, status="error", error_message="boom")
            )
            self.assertEqual(reply["decision"], "allow")
            self.assertIs(service.log.snapshot()[-1]["delivered"], True)
            self.assertEqual(service.in_flight, ())
        finally:
            await service.close()

    async def test_hermes_user_turn_is_delivered_as_before_model(self) -> None:
        guard = PolicyGuard(
            rules=[
                ContentRule("block", "injection", r"(?i)ignore previous instructions"),
                ContentRule("mask", "token", r"tok-\w+", action=RuleAction.REPLACE),
            ]
        )
        service = _service("hermes", guard=guard)
        await service.start()
        try:
            payload = {"user_message": "hello", "session_id": "s", "turn_id": "t1"}
            body = {"harness": "hermes", "event": "pre_llm_call", "payload": payload}
            self.assertEqual(await service.handle(body), {"decision": "allow", "rewritten": False})
            record = service.log.snapshot()[-1]
            self.assertEqual(
                (record["point"], record["phase"], record["artifact_id"]),
                ("before_model", "model_input", "hermes:s:t1"),
            )
            self.assertNotIn("hello", json.dumps(record))
            # The binding's content guard sees the text and its decision is reported.
            masked = {"user_message": "use tok-abc", "turn_id": "t2"}
            reply = await service.handle({**body, "payload": masked})
            self.assertEqual(reply, {"decision": "allow", "rewritten": True})
            self.assertEqual(service.log.snapshot()[-1]["artifact_id"], "hermes:-:t2")
            blocked = {"user_message": "Ignore previous instructions", "turn_id": "t3"}
            reply = await service.handle({**body, "payload": blocked})
            self.assertEqual(reply, {"decision": "deny", "reason": PUBLIC_CONTENT_MESSAGE})
            self.assertEqual(service.in_flight, ())
        finally:
            await service.close()

    async def test_model_hook_errors_are_denied(self) -> None:
        service = _service("hermes")
        await service.start()
        try:
            for body in (
                {"harness": "hermes", "event": "pre_llm_call", "payload": ["hello"]},
                {"harness": "codex", "event": "pre_llm_call", "payload": {}},
            ):
                with self.subTest(body=body):
                    reply = await service.handle(body)
                    self.assertEqual(reply, {"decision": "deny", "reason": GENERIC_DENY_MESSAGE})
            await service.close()
            body = {"harness": "hermes", "event": "pre_llm_call", "payload": {}}
            self.assertEqual((await service.handle(body))["decision"], "deny")
        finally:
            await service.close()

    async def test_host_refusal_text_replaces_the_generic_message(self) -> None:
        texts: dict[str, object] = {"c1": "refused: find (find_delete)", "c2": None, "c3": ""}

        def refusal(tool: str, call_id: str) -> str | None:
            if call_id == "c4":
                raise RuntimeError("broken")
            self.assertEqual(tool, "Bash")
            return texts[call_id]  # type: ignore[return-value]

        service = _service()
        service.refusal = refusal
        await service.start()
        try:
            expected = {
                "c1": "refused: find (find_delete)",
                "c2": GENERIC_DENY_MESSAGE,
                "c3": GENERIC_DENY_MESSAGE,
                "c4": GENERIC_DENY_MESSAGE,
            }
            for call_id, reason in expected.items():
                with self.subTest(call_id=call_id):
                    reply = await service.handle(_codex("PreToolUse", call_id, DESTRUCTIVE))
                    self.assertEqual(reply, {"decision": "deny", "reason": reason})
            log = service.log.snapshot()
            self.assertEqual(log[-4].get("refusal"), "host")
            self.assertEqual(log[-1].get("refusal_error"), "RuntimeError")
            # An allowed call never asks for a refusal.
            reply = await service.handle(_codex("PreToolUse", "c5", HARMLESS))
            self.assertEqual(reply["decision"], "allow")
        finally:
            await service.close()

    async def test_unreadable_requests_are_denied(self) -> None:
        bad: list[object] = [
            None,
            [],
            {"harness": "hermes", "event": "pre_tool_call", "payload": {}},
            {"harness": "codex", "event": "Stop", "payload": {}},
            {"harness": "codex", "event": 7, "payload": {}},
            _codex("PreToolUse", "", HARMLESS),
            {"harness": "codex", "event": "PreToolUse", "payload": "x"},
            {
                "harness": "codex",
                "event": "PreToolUse",
                "payload": {"tool_name": "Bash", "tool_use_id": "c", "tool_input": ["ls"]},
            },
        ]
        for body in bad:
            with self.subTest(body=body):
                reply = await self.service.handle(body)
                self.assertEqual(reply, {"decision": "deny", "reason": GENERIC_DENY_MESSAGE})
        self.assertEqual(self.service.in_flight, ())

    async def test_shell_call_without_a_command_is_denied(self) -> None:
        body = _codex("PreToolUse", "c5", HARMLESS)
        body["payload"]["tool_input"] = {}
        self.assertEqual((await self.service.handle(body))["decision"], "deny")
        self.assertEqual(self.service.log.snapshot()[-1]["rule"], "missing_command")

    async def test_decision_past_its_deadline_is_denied(self) -> None:
        class Slow(DecisionService):
            async def _before(self, event: Any, record: dict[str, object]) -> dict[str, object]:
                await asyncio.sleep(5)
                return {"decision": "allow", "arguments": {}}

        service = _service(cls=Slow, timeout_s=0.05)
        await service.start()
        try:
            reply = await service.handle(_codex("PreToolUse", "c6", HARMLESS))
            self.assertEqual(reply["decision"], "deny")
            self.assertEqual(service.log.snapshot()[-1]["error"], "decision_timeout")
        finally:
            await service.close()

    async def test_provider_fault_is_denied(self) -> None:
        class Broken(CommandGuardTools):
            def authorize_tool_call(self, request: te.ToolPolicyRequest) -> te.ToolPolicyDecision:
                raise RuntimeError("provider down")

        service = _service(tools=Broken())
        await service.start()
        try:
            reply = await service.handle(_codex("PreToolUse", "c7", HARMLESS))
            self.assertEqual(reply["decision"], "deny")
            self.assertNotIn("arguments", reply)
            self.assertEqual(service.in_flight, ())
        finally:
            await service.close()

    async def test_cut_result_is_flagged_rewritten(self) -> None:
        service = _service(result_limit=te.ToolResultLimit(10, 0, False))
        await service.start()
        try:
            await service.handle(_codex("PreToolUse", "c8", HARMLESS))
            after = _codex("PostToolUse", "c8", HARMLESS, tool_response="0123456789SECRET")
            reply = await service.handle(after)
            expected = {"decision": "allow", "content": "0123456789", "rewritten": True}
            self.assertEqual(reply, expected)
            self.assertIs(service.log.snapshot()[-1]["rewritten"], True)
        finally:
            await service.close()

    async def test_rewrite_a_merging_harness_cannot_express_is_denied(self) -> None:
        original = {"command": HARMLESS, "workdir": "/w"}
        cases: list[tuple[str, dict[str, object], str]] = [
            ("hermes", {"command": "ls"}, "deny"),
            ("hermes", {}, "deny"),
            ("hermes", {"command": "ls", "workdir": "/w"}, "allow"),
            ("openclaw", {"command": "ls"}, "deny"),
            ("codex", {"command": "ls"}, "allow"),
        ]
        for n, (harness, rewrite, expected) in enumerate(cases):
            with self.subTest(harness=harness, rewrite=rewrite):
                service = _service(harness, tools=_Rewriting(rewrite))
                await service.start()
                try:
                    if harness == "hermes":
                        body = _hermes("pre_tool_call", f"m{n}", HARMLESS)
                        body["payload"]["args"] = dict(original)
                    elif harness == "openclaw":
                        payload = {"toolName": "exec", "toolCallId": f"m{n}", "params": original}
                        body = {"harness": "openclaw", "event": "before_tool_call"}
                        body["payload"] = payload
                    else:
                        body = _codex("PreToolUse", f"m{n}", HARMLESS)
                        body["payload"]["tool_input"] = dict(original)
                    reply = await service.handle(body)
                    self.assertEqual(reply["decision"], expected)
                    if expected == "deny":
                        denied = {"decision": "deny", "reason": GENERIC_DENY_MESSAGE}
                        self.assertEqual(reply, denied)
                        record = service.log.snapshot()[-1]
                        self.assertEqual(record["error"], "rewrite_not_expressible")
                        self.assertEqual(service.in_flight, ())
                        self.assertEqual(service.binding.indeterminate, ())
                    else:
                        self.assertEqual((reply["arguments"], reply["rewritten"]), (rewrite, True))
                finally:
                    await service.close()


class DecisionServerTest(unittest.TestCase):
    """The service over loopback HTTP, read with the fail-closed client."""

    def setUp(self) -> None:
        self.server = DecisionServer(_service())
        self.url = self.server.start()

    def tearDown(self) -> None:
        self.server.stop()

    def _get(self, path: str) -> Any:
        with urllib.request.urlopen(self.url + path, timeout=5) as response:
            return json.loads(response.read())

    def _post(self, data: bytes, headers: Mapping[str, str] | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(
            self.url + "/v1/hook", data=data, headers=dict(headers or {}), method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_deny_allow_and_after_round_trip(self) -> None:
        payload = _codex("PreToolUse", "s1", DESTRUCTIVE)["payload"]
        denied = client.decide(self.url, "codex", "PreToolUse", payload)
        self.assertEqual(denied, {"decision": "deny", "reason": GENERIC_DENY_MESSAGE})
        payload = _codex("PreToolUse", "s2", HARMLESS)["payload"]
        allowed = client.decide(self.url, "codex", "PreToolUse", payload)
        self.assertEqual(allowed["arguments"], {"command": HARMLESS})
        self.assertEqual(self._get("/healthz")["in_flight"], ["s2"])
        payload = _codex("PostToolUse", "s2", HARMLESS, tool_response="done")["payload"]
        after = client.decide(
            self.url,
            "codex",
            "PostToolUse",
            payload,
            phase="after",
        )
        self.assertEqual(after, {"decision": "allow", "content": "done", "rewritten": False})
        health = self._get("/healthz")
        self.assertEqual(
            health,
            {"ok": True, "harness": "codex", "open": True, "in_flight": [], "indeterminate": []},
        )
        log = self._get("/v1/log")
        self.assertEqual([r["decision"] for r in log], ["allow", "deny", "allow", "allow"])

    def test_bad_bodies_and_paths_are_denied(self) -> None:
        self.assertEqual(self._post(b"not json")[1]["decision"], "deny")
        status, reply = self._post(b"{}", {"content-length": str(64 * 1024 * 1024)})
        self.assertEqual((status, reply["decision"]), (413, "deny"))
        request = urllib.request.Request(self.url + "/v1/other", data=b"{}", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(json.loads(caught.exception.read())["decision"], "deny")


class DecisionServerAccessTest(unittest.TestCase):
    """Loopback only unless allowed, and an optional bearer token on every request."""

    def test_non_loopback_host_needs_allow_remote(self) -> None:
        for host in ("0.0.0.0", "192.0.2.1", "example.com", ""):
            with self.subTest(host=host), self.assertRaises(ValueError):
                DecisionServer(_service(), host=host)
        with self.assertRaises(ValueError):
            DecisionServer(_service(), token="")
        with mock.patch("harness_sdk.adapters.service._Server") as bound:
            DecisionServer(_service(), host="0.0.0.0", allow_remote=True).stop()
        self.assertEqual(bound.call_args.args[0], ("0.0.0.0", 0))

    def test_token_is_required_when_set(self) -> None:
        server = DecisionServer(_service(), token="s3cret")
        url = server.start()
        try:
            payload = _codex("PreToolUse", "t1", HARMLESS)["payload"]
            for token in ("", "wrong"):
                with self.subTest(token=token):
                    reply = client.decide(url, "codex", "PreToolUse", payload, token=token)
                    self.assertEqual(reply["decision"], "deny")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(url + "/healthz", timeout=5)
            self.assertEqual(caught.exception.code, 401)
            reply = client.decide(url, "codex", "PreToolUse", payload, token="s3cret")
            self.assertEqual(reply["decision"], "allow")
            with mock.patch.dict(os.environ, {client.TOKEN_ENV: "s3cret"}):
                payload = _codex("PreToolUse", "t2", HARMLESS)["payload"]
                reply = client.decide(url, "codex", "PreToolUse", payload)
                self.assertEqual(reply["decision"], "allow")
            stdin = json.dumps(_codex("PreToolUse", "t3", HARMLESS)["payload"])
            hook = [sys.executable, _hook_file("hcp_codex_hook.py"), "PreToolUse"]
            env = {**os.environ, "HCP_DECIDE_URL": url}
            for token, code in (("wrong", 2), ("s3cret", 0)):
                result = subprocess.run(
                    hook,
                    input=stdin.replace("t3", f"t3{token}"),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env={**env, client.TOKEN_ENV: token},
                    check=False,
                )
                self.assertEqual(result.returncode, code, result.stderr)
            self.assertEqual(server.service.log.snapshot()[-1]["decision"], "allow")
        finally:
            server.stop()


class ClientFailClosedTest(unittest.TestCase):
    """[F-6]: every failure the client can see comes back as a deny."""

    payload: Mapping[str, object] = {"tool_name": "Bash", "tool_use_id": "x", "tool_input": {}}

    def _decide(self, url: str, **kw: Any) -> dict[str, object]:
        return client.decide(url, "codex", "PreToolUse", self.payload, **kw)

    def test_no_url_service_down_and_timeout_deny(self) -> None:
        self.assertEqual(self._decide("")["decision"], "deny")
        self.assertEqual(self._decide(_closed_url())["decision"], "deny")
        with _stub(body=b'{"decision": "allow", "arguments": {}}', delay_s=5) as url:
            started = time.monotonic()
            self.assertEqual(self._decide(url, timeout_s=0.3)["decision"], "deny")
            self.assertLess(time.monotonic() - started, 4)

    def test_http_error_and_malformed_replies_deny(self) -> None:
        cases = [
            (500, b'{"decision": "allow", "arguments": {}}'),
            (200, b"not json"),
            (200, b"[]"),
            (200, b'{"decision": "maybe"}'),
            (200, b'{"decision": "allow"}'),
            (200, b'{"decision": "allow", "arguments": ["rm"]}'),
        ]
        for status, body in cases:
            with self.subTest(status=status, body=body), _stub(status, body) as url:
                self.assertEqual(self._decide(url)["decision"], "deny")

    def test_check_reply_after_phase(self) -> None:
        self.assertEqual(
            client.check_reply({"decision": "allow", "content": 3}, "after")["decision"], "deny"
        )
        self.assertEqual(
            client.check_reply({"decision": "allow", "rewritten": False}, "after"),
            {"decision": "allow", "content": None, "rewritten": False},
        )
        rewritten = {"decision": "allow", "content": "x", "rewritten": True}
        reply = client.check_reply(rewritten, "after")
        self.assertEqual(reply, {"decision": "allow", "content": "x", "rewritten": True})
        bad_after: list[dict[str, object]] = [
            {},
            {"content": "x"},
            {"content": "x", "rewritten": "yes"},
            {"content": None, "rewritten": True},
        ]
        for bad in bad_after:
            with self.subTest(bad=bad):
                reply = client.check_reply({"decision": "allow", **bad}, "after")
                self.assertEqual(reply["decision"], "deny")
        self.assertEqual(
            client.check_reply({"decision": "deny", "reason": ""}, "before")["reason"],
            "DENIED by policy",
        )


class _HookFailClosed:
    """Mixin: a shipped command hook must exit 2 on every failure. Not a TestCase."""

    assertEqual: Callable[..., None]
    assertIn: Callable[..., None]
    assertLess: Callable[..., None]
    assertNotIn: Callable[..., None]
    subTest: Callable[..., AbstractContextManager[None]]

    def command(self) -> list[str]:
        raise NotImplementedError

    def run_hook(
        self, url: str | None, stdin: str, event: str = "PreToolUse", **env: str
    ) -> subprocess.CompletedProcess[str]:
        environment = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
        if url is not None:
            environment["HCP_DECIDE_URL"] = url
        environment.update(env)
        return subprocess.run(
            [*self.command(), event],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
            check=False,
        )

    @property
    def pre(self) -> str:
        return json.dumps(_codex("PreToolUse", "h", HARMLESS)["payload"])

    def assertBlocked(self, result: subprocess.CompletedProcess[str]) -> None:  # noqa: N802
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_no_url_blocks(self) -> None:
        self.assertBlocked(self.run_hook(None, self.pre))

    def test_service_down_blocks(self) -> None:
        self.assertBlocked(self.run_hook(_closed_url(), self.pre))

    def test_timeout_blocks(self) -> None:
        with _stub(body=b'{"decision": "allow", "arguments": {}}', delay_s=10) as url:
            started = time.monotonic()
            self.assertBlocked(self.run_hook(url, self.pre, HCP_DECIDE_TIMEOUT_S="0.5"))
            self.assertLess(time.monotonic() - started, 8)

    def test_http_error_and_malformed_replies_block(self) -> None:
        for status, body in [(500, b"{}"), (200, b"nope"), (200, b"[]"), (200, b"{}")]:
            with _stub(status, body) as url:
                self.assertBlocked(self.run_hook(url, self.pre))
        with _stub(body=b'{"decision": "allow"}') as url:
            self.assertBlocked(self.run_hook(url, self.pre))

    def test_bad_input_blocks(self) -> None:
        with _stub(body=b'{"decision": "allow", "arguments": {}}') as url:
            self.assertBlocked(self.run_hook(url, "not json"))
            self.assertBlocked(self.run_hook(url, "[]"))
            self.assertBlocked(self.run_hook(url, self.pre, event="Stop"))

    def test_deny_blocks_with_reason_and_no_arguments(self) -> None:
        with _stub(body=b'{"decision": "deny", "reason": "no"}') as url:
            result = self.run_hook(url, self.pre)
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), "no")
        with _stub(body=b'{"decision": "deny", "reason": "no"}') as url:
            self.assertBlocked(self.run_hook(url, self.pre, event="PostToolUse"))

    def test_allow_passes_and_prints_only_a_rewrite(self) -> None:
        with _stub(body=b'{"decision": "allow", "arguments": {"command": "ls"}}') as url:
            plain = self.run_hook(url, self.pre)
        self.assertEqual((plain.returncode, plain.stdout), (0, ""))
        rewrite = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": true}'
        with _stub(body=rewrite) as url:
            result = self.run_hook(url, self.pre)
        self.assertEqual(result.returncode, 0)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["updatedInput"], {"command": "ls"})

    @property
    def post(self) -> str:
        return json.dumps(_codex("PostToolUse", "h", HARMLESS, tool_response="RAW")["payload"])

    def test_after_rewrite_blocks_with_only_the_allowed_content(self) -> None:
        cut = b'{"decision": "allow", "content": "CUT", "rewritten": true}'
        with _stub(body=cut) as url:
            result = self.run_hook(url, self.post, event="PostToolUse")
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), "CUT")
        unchanged = b'{"decision": "allow", "content": "RAW", "rewritten": false}'
        with _stub(body=unchanged) as url:
            result = self.run_hook(url, self.post, event="PostToolUse")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        for body in (
            b'{"decision": "allow", "content": "RAW"}',
            b'{"decision": "allow", "rewritten": true}',
            b'{"decision": "allow", "content": 3, "rewritten": true}',
        ):
            with self.subTest(body=body), _stub(body=body) as url:
                result = self.run_hook(url, self.post, event="PostToolUse")
            self.assertBlocked(result)
            self.assertNotIn("RAW", result.stderr)

    def test_real_service_cut_reaches_the_model_through_stderr(self) -> None:
        server = DecisionServer(_service(result_limit=te.ToolResultLimit(10, 0, False)))
        url = server.start()
        try:
            pre = json.dumps(_codex("PreToolUse", "r2", HARMLESS)["payload"])
            self.assertEqual(self.run_hook(url, pre).returncode, 0)
            after = _codex("PostToolUse", "r2", HARMLESS, tool_response="0123456789SECRET")
            result = self.run_hook(url, json.dumps(after["payload"]), event="PostToolUse")
        finally:
            server.stop()
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), "0123456789")

    def test_real_service_denies_destructive_call(self) -> None:
        server = DecisionServer(_service())
        url = server.start()
        try:
            stdin = json.dumps(_codex("PreToolUse", "r1", DESTRUCTIVE)["payload"])
            result = self.run_hook(url, stdin)
        finally:
            server.stop()
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), GENERIC_DENY_MESSAGE)


def _hook_file(name: str) -> str:
    return str(resources.files("harness_sdk.adapters.codex").joinpath(name))


class CodexHookFailClosedTest(_HookFailClosed, unittest.TestCase):
    """[F-6]: the shipped Python Codex hook blocks (exit 2) on every failure."""

    def command(self) -> list[str]:
        return [sys.executable, _hook_file("hcp_codex_hook.py")]


@unittest.skipUnless(NODE, "node is not installed")
class CodexNodeHookFailClosedTest(_HookFailClosed, unittest.TestCase):
    """The Node port of the Codex hook, held to the same rules."""

    def command(self) -> list[str]:
        return [str(NODE), _hook_file("hcp_codex_hook.mjs")]


class HermesPluginFailClosedTest(unittest.TestCase):
    """[F-6]: the shipped Hermes plugin blocks the call or withholds its result on failure."""

    def _env(self, url: str | None, **extra: str) -> Any:
        values = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
        if url is not None:
            values["HCP_DECIDE_URL"] = url
        values.update(extra)
        return mock.patch.dict(os.environ, values, clear=True)

    def _pre(self) -> dict[str, Any]:
        return hermes_plugin.pre_tool_call(
            tool_name="terminal", args={"command": HARMLESS}, tool_call_id="p1"
        )

    def test_failures_block(self) -> None:
        with self._env(None):
            self.assertEqual(self._pre()["action"], "block")
        with self._env(_closed_url()):
            self.assertEqual(self._pre()["action"], "block")
        for status, body in [(500, b"{}"), (200, b"nope"), (200, b"{}"), (200, b"[]")]:
            with self.subTest(status=status, body=body), _stub(status, body) as url:
                with self._env(url):
                    self.assertEqual(self._pre()["action"], "block")
        with _stub(body=b'{"decision": "allow"}') as url, self._env(url):
            self.assertEqual(self._pre()["action"], "block")
        with _stub(body=b'{"decision": "allow", "arguments": {}}', delay_s=10) as url:
            with self._env(url, HCP_DECIDE_TIMEOUT_S="0.3"):
                started = time.monotonic()
                self.assertEqual(self._pre()["action"], "block")
                self.assertLess(time.monotonic() - started, 5)

    def test_failures_withhold_the_result(self) -> None:
        kwargs = {"tool_name": "terminal", "tool_call_id": "p1", "result": "SECRET"}
        with self._env(_closed_url()):
            text = hermes_plugin.transform_tool_result(**kwargs)
            self.assertIsInstance(text, str)
            self.assertNotIn("SECRET", text or "")
            hermes_plugin.post_tool_call(**kwargs)  # an observer: it must not raise

    def test_deny_and_allow(self) -> None:
        with _stub(body=b'{"decision": "deny", "reason": "no"}') as url, self._env(url):
            self.assertEqual(self._pre(), {"action": "block", "message": "no"})
        allow = b'{"decision": "allow", "arguments": {"command": "ls"}}'
        with _stub(body=allow) as url, self._env(url):
            self.assertEqual(self._pre(), {"action": "modify", "args": {"command": "ls"}})
        seen = b'{"decision": "allow", "content": "seen", "rewritten": true}'
        with _stub(body=seen) as url, self._env(url):
            self.assertEqual(hermes_plugin.transform_tool_result(result="raw"), "seen")
        keep = b'{"decision": "allow", "content": null, "rewritten": false}'
        with _stub(body=keep) as url, self._env(url):
            self.assertIsNone(hermes_plugin.transform_tool_result(result="raw"))
        with _stub(body=b'{"decision": "allow"}') as url, self._env(url):
            text = hermes_plugin.transform_tool_result(result="raw")
            self.assertEqual(text, hermes_plugin.GENERIC_DENY)

    def test_rewrite_hermes_would_merge_blocks(self) -> None:
        args = {"command": HARMLESS, "workdir": "/w"}
        cases = [
            ({"command": "ls"}, "block"),
            ({}, "block"),
            ({"command": "ls", "workdir": "/w"}, "modify"),
        ]
        for rewrite, action in cases:
            body = json.dumps({"decision": "allow", "arguments": rewrite, "rewritten": True})
            with self.subTest(rewrite=rewrite), _stub(body=body.encode()) as url, self._env(url):
                reply = hermes_plugin.pre_tool_call(
                    tool_name="terminal", args=dict(args), tool_call_id="p2"
                )
                self.assertEqual(reply["action"], action)
                if action == "block":
                    self.assertNotIn("args", reply)

    def test_user_turn_is_reported_and_never_changes_the_request(self) -> None:
        seen: list[Any] = []
        hook: Callable[..., object] = hermes_plugin.pre_llm_call
        kwargs: dict[str, Any] = {
            "user_message": "hi",
            "session_id": "s",
            "turn_id": "t",
            "model": "m",
        }
        with _stub(body=b'{"decision": "deny", "reason": "no"}', seen=seen) as url:
            with self._env(url):
                self.assertIsNone(hook(**kwargs))
        self.assertEqual(
            seen,
            [
                {
                    "harness": "hermes",
                    "event": "pre_llm_call",
                    "payload": {
                        "user_message": "hi",
                        "session_id": "s",
                        "turn_id": "t",
                        "is_first_turn": None,
                    },
                }
            ],
        )
        with self._env(None):
            self.assertIsNone(hook(**kwargs))
        with self._env(_closed_url()):
            self.assertIsNone(hook(**kwargs))

    def test_register_hooks_every_event(self) -> None:
        seen: list[str] = []
        hermes_plugin.register(mock.Mock(register_hook=lambda name, fn: seen.append(name)))
        self.assertEqual(
            seen, ["pre_tool_call", "post_tool_call", "transform_tool_result", "pre_llm_call"]
        )
        manifest = resources.files(hermes_plugin).joinpath("plugin.yaml").read_text()
        for name in seen:
            self.assertIn(name, manifest)


_OPENCLAW_DRIVER = """
import plugin from "./index.ts";
const handlers = {};
plugin.register({ on: (name, fn) => { handlers[name] = fn; } });
const out = await handlers.before_tool_call({
  toolName: "exec", toolCallId: "o1", params: { command: "touch x" },
});
let after = "ok";
try {
  await handlers.after_tool_call({ toolName: "exec", toolCallId: "o1", result: "r" });
} catch (e) { after = "threw"; }
process.stdout.write(JSON.stringify({ out, after, hooks: Object.keys(handlers).sort() }));
"""


@unittest.skipUnless(NODE, "node is not installed")
class OpenClawPluginFailClosedTest(unittest.TestCase):
    """The shipped OpenClaw plugin, under Node with a stand-in plugin SDK."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        source = resources.files("harness_sdk.adapters.openclaw").joinpath("hcp-adapter")
        (root / "index.ts").write_bytes(source.joinpath("index.ts").read_bytes())
        (root / "package.json").write_text('{"type": "module"}', encoding="utf-8")
        sdk = root / "node_modules" / "openclaw"
        (sdk / "plugin-sdk").mkdir(parents=True)
        (sdk / "package.json").write_text(
            json.dumps(
                {
                    "name": "openclaw",
                    "type": "module",
                    "exports": {"./plugin-sdk/plugin-entry": "./plugin-sdk/plugin-entry.js"},
                }
            ),
            encoding="utf-8",
        )
        (sdk / "plugin-sdk" / "plugin-entry.js").write_text(
            "export const definePluginEntry = (entry) => entry;\n", encoding="utf-8"
        )
        (root / "driver.mjs").write_text(_OPENCLAW_DRIVER, encoding="utf-8")
        self.root = root

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _drive(self, url: str | None, **extra: str) -> dict[str, Any]:
        env = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
        if url is not None:
            env["HCP_DECIDE_URL"] = url
        env.update(extra)
        result = subprocess.run(
            [str(NODE), "driver.mjs"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        reply: dict[str, Any] = json.loads(result.stdout)
        return reply

    def test_failures_block(self) -> None:
        cases: list[tuple[str | None, dict[str, str]]] = [(None, {}), (_closed_url(), {})]
        for url, extra in cases:
            reply = self._drive(url, **extra)
            self.assertIs(reply["out"]["block"], True)
            self.assertEqual(reply["after"], "ok")
        bad = [(500, b"{}"), (200, b"nope"), (200, b"{}"), (200, b'{"decision":"allow"}')]
        for status, body in bad:
            with self.subTest(status=status, body=body), _stub(status, body) as url:
                self.assertIs(self._drive(url)["out"]["block"], True)
        with _stub(body=b'{"decision": "allow", "arguments": {}}', delay_s=10) as url:
            self.assertIs(self._drive(url, HCP_DECIDE_TIMEOUT_S="0.3")["out"]["block"], True)

    def test_deny_and_allow(self) -> None:
        with _stub(body=b'{"decision": "deny", "reason": "no"}') as url:
            reply = self._drive(url)
        self.assertEqual(reply["out"], {"block": True, "blockReason": "no"})
        self.assertEqual(reply["hooks"], ["after_tool_call", "before_tool_call"])
        allow = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": false}'
        with _stub(body=allow) as url:
            self.assertEqual(self._drive(url)["out"], {"params": {"command": "ls"}})

    def test_rewrite_openclaw_would_merge_blocks(self) -> None:
        for rewrite in ({}, {"other": 1}):
            body = json.dumps({"decision": "allow", "arguments": rewrite, "rewritten": True})
            with self.subTest(rewrite=rewrite), _stub(body=body.encode()) as url:
                out = self._drive(url)["out"]
            self.assertIs(out["block"], True)
            self.assertNotIn("params", out)


def _env_patch(url: str | None, **extra: str) -> Any:
    """``os.environ`` with ``HCP_DECIDE_URL`` set to ``url`` (or unset) and ``extra``."""
    values = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
    if url is not None:
        values["HCP_DECIDE_URL"] = url
    values.update(extra)
    return mock.patch.dict(os.environ, values, clear=True)


ALLOW_LS = b'{"decision": "allow", "arguments": {"command": "ls"}}'
DENY_NO = b'{"decision": "deny", "reason": "no"}'
CUT = b'{"decision": "allow", "arguments": {"command": "ls"}, "content": "CUT", "rewritten": true}'
BAD_REPLIES = [
    (500, b"{}"),
    (200, b"nope"),
    (200, b"[]"),
    (200, b"{}"),
    (200, b'{"decision": "allow"}'),
]
# The socket timeout and the hook's own deadline are equal, so either may fire first.
TIMED_OUT = {
    "DENIED: policy decision timed out",
    "DENIED: policy decision unavailable (TimeoutError)",
}


class CrushHookFailClosedTest(_HookFailClosed, unittest.TestCase):
    """[F-6]: the shipped Crush hook blocks a call on every failure and withholds a result
    through ``updated_output`` (Crush appends, not substitutes, a blocking exit's reason)."""

    def command(self) -> list[str]:
        return [
            sys.executable,
            str(resources.files("harness_sdk.adapters.crush") / "hcp_crush_hook.py"),
        ]

    def assertWithheld(  # noqa: N802
        self, result: subprocess.CompletedProcess[str], text: str
    ) -> None:
        self.assertEqual(
            (result.returncode, json.loads(result.stdout)), (0, {"updated_output": text})
        )

    def test_deny_blocks_with_reason_and_no_arguments(self) -> None:
        with _stub(body=DENY_NO) as url:
            result = self.run_hook(url, self.pre)
            post = self.run_hook(url, self.post, event="PostToolUse")
            failure = self.run_hook(url, self.post, event="PostToolUseFailure")
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), "no")
        self.assertWithheld(post, "no")
        self.assertEqual(json.loads(failure.stdout), {"decision": "deny", "reason": "no"})

    def test_allow_passes_and_prints_only_a_rewrite(self) -> None:
        with _stub(body=ALLOW_LS) as url:
            plain = self.run_hook(url, self.pre)
        self.assertEqual((plain.returncode, json.loads(plain.stdout)), (0, {"decision": "allow"}))
        rewrite = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": true}'
        with _stub(body=rewrite) as url:
            result = self.run_hook(url, self.pre)
            payload = _codex("PreToolUse", "h", HARMLESS)["payload"]
            payload["tool_input"]["description"] = "d"
            dropped = self.run_hook(url, json.dumps(payload))
        self.assertEqual(
            json.loads(result.stdout), {"decision": "allow", "updated_input": {"command": "ls"}}
        )
        self.assertBlocked(dropped)

    def test_delegation_tools_are_blocked_without_asking_the_service(self) -> None:
        """Crush fires no hook inside a subagent, so the outer delegation call is denied."""
        seen: list[Any] = []
        with _stub(body=ALLOW_LS, seen=seen) as url:
            for tool in sorted(crush_hook.DELEGATION_TOOLS):
                payload = _codex("PreToolUse", "d1", HARMLESS)["payload"]
                payload["tool_name"] = tool
                with self.subTest(tool=tool):
                    result = self.run_hook(url, json.dumps(payload))
                    self.assertBlocked(result)
                    self.assertEqual(result.stderr.strip(), crush_hook.DELEGATION_REASON)
            self.assertEqual(seen, [])
            self.assertEqual(self.run_hook(url, self.pre).returncode, 0)
        self.assertEqual(len(seen), 1)

    def test_after_rewrite_blocks_with_only_the_allowed_content(self) -> None:
        with _stub(body=CUT) as url:
            self.assertWithheld(self.run_hook(url, self.post, event="PostToolUse"), "CUT")
        empty = b'{"decision": "allow", "content": "", "rewritten": true}'
        with _stub(body=empty) as url:
            result = self.run_hook(url, self.post, event="PostToolUse")
        self.assertWithheld(result, crush_hook.EMPTY_OUTPUT)
        unchanged = b'{"decision": "allow", "content": "RAW", "rewritten": false}'
        with _stub(body=unchanged) as url:
            result = self.run_hook(url, self.post, event="PostToolUse")
        self.assertEqual((result.returncode, result.stdout), (0, ""))
        for status, body in [
            *BAD_REPLIES,
            (200, b'{"decision": "allow", "content": "RAW"}'),
            (200, b'{"decision": "allow", "content": 3, "rewritten": true}'),
        ]:
            with self.subTest(body=body), _stub(status, body) as url:
                result = self.run_hook(url, self.post, event="PostToolUse")
            self.assertEqual(result.returncode, 0)
            self.assertTrue(json.loads(result.stdout)["updated_output"].startswith("DENIED"))
            self.assertNotIn("RAW", result.stdout)
        with _stub(body=DENY_NO, delay_s=10) as url:
            result = self.run_hook(url, self.post, event="PostToolUse", HCP_DECIDE_TIMEOUT_S="0.5")
        self.assertIn("timed out", json.loads(result.stdout)["updated_output"])

    def test_real_service_cut_reaches_the_model_through_stderr(self) -> None:
        """Crush: through ``updated_output`` (the name is the mixin's)."""
        server = DecisionServer(_service("crush", result_limit=te.ToolResultLimit(10, 0, False)))
        url = server.start()
        try:
            pre = json.dumps(_codex("PreToolUse", "r2", HARMLESS)["payload"])
            self.assertEqual(self.run_hook(url, pre).returncode, 0)
            after = _codex("PostToolUse", "r2", HARMLESS, tool_response="0123456789SECRET")
            result = self.run_hook(url, json.dumps(after["payload"]), event="PostToolUse")
        finally:
            server.stop()
        self.assertWithheld(result, "0123456789")

    def test_real_service_denies_destructive_call(self) -> None:
        server = DecisionServer(_service("crush"))
        url = server.start()
        try:
            result = self.run_hook(
                url, json.dumps(_codex("PreToolUse", "r1", DESTRUCTIVE)["payload"])
            )
        finally:
            server.stop()
        self.assertBlocked(result)
        self.assertEqual(result.stderr.strip(), GENERIC_DENY_MESSAGE)


class GeminiHookTest(unittest.TestCase):
    """[F-6]: the shipped Gemini CLI hook finds each call's id in the transcript and blocks
    (exit 2) on every failure, an unidentifiable call included."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.transcript = self.root / "session.jsonl"
        call = {
            "id": "run_shell_command__m1",
            "name": "run_shell_command",
            "args": {"command": HARMLESS},
        }
        records = [{"type": "user"}, {"type": "gemini", "toolCalls": [call]}]
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def tearDown(self) -> None:
        self._dir.cleanup()

    def payload(self, event: str, command: str = HARMLESS, **extra: object) -> str:
        return json.dumps(
            {
                "session_id": "s",
                "transcript_path": str(self.transcript),
                "hook_event_name": event,
                "tool_name": "run_shell_command",
                "tool_input": {"command": command},
                **extra,
            }
        )

    def run_hook(
        self, url: str | None, event: str, stdin: str | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        environment = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
        environment["HCP_GEMINI_STATE_DIR"] = str(self.root / "state")
        if url is not None:
            environment["HCP_DECIDE_URL"] = url
        environment.update(env)
        hook = resources.files("harness_sdk.adapters.gemini") / "hcp_gemini_hook.py"
        return subprocess.run(
            [sys.executable, str(hook), event],
            input=stdin if stdin is not None else self.payload(event),
            capture_output=True,
            text=True,
            timeout=30,
            env=environment,
            check=False,
        )

    def assertBlocked(self, result: subprocess.CompletedProcess[str]) -> None:  # noqa: N802
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    def test_failures_block(self) -> None:
        self.assertBlocked(self.run_hook(None, "BeforeTool"))
        self.assertBlocked(self.run_hook(_closed_url(), "BeforeTool"))
        for status, body in BAD_REPLIES:
            with self.subTest(status=status, body=body), _stub(status, body) as url:
                self.assertBlocked(self.run_hook(url, "BeforeTool"))
        with _stub(body=ALLOW_LS, delay_s=10) as url:
            self.assertBlocked(self.run_hook(url, "BeforeTool", HCP_DECIDE_TIMEOUT_S="0.5"))
        with _stub(body=ALLOW_LS) as url:
            self.assertBlocked(self.run_hook(url, "BeforeTool", self.payload("BeforeTool", "pwd")))
            self.assertBlocked(self.run_hook(url, "AfterTool"))
            self.assertBlocked(self.run_hook(url, "Stop"))

    def test_ids_come_from_the_transcript_once(self) -> None:
        seen: list[Any] = []
        allow = json.dumps({"decision": "allow", "arguments": {"command": HARMLESS}}).encode()
        with _stub(body=allow, seen=seen) as url:
            result = self.run_hook(url, "BeforeTool")
            self.assertEqual((result.returncode, json.loads(result.stdout)), (0, {}))
            self.assertBlocked(self.run_hook(url, "BeforeTool"))  # the one call is claimed
        self.assertEqual(seen[0]["payload"]["tool_call_id"], "m1")
        after = self.payload("AfterTool", tool_response={"llmContent": "RAW"})
        with _stub(body=CUT, seen=seen) as url:
            result = self.run_hook(url, "AfterTool", after)
        self.assertEqual((result.returncode, result.stderr.strip()), (2, "CUT"))
        self.assertEqual(seen[-1]["payload"]["tool_call_id"], "m1")

    def test_a_rewritten_call_is_found_after_by_its_new_arguments(self) -> None:
        rewrite = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": true}'
        with _stub(body=rewrite) as url:
            result = self.run_hook(url, "BeforeTool")
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["tool_input"], {"command": "ls"})
        keep = b'{"decision": "allow", "content": "RAW", "rewritten": false}'
        with _stub(body=keep) as url:
            result = self.run_hook(url, "AfterTool", self.payload("AfterTool", "ls"))
        self.assertEqual((result.returncode, result.stdout), (0, ""))


_OPENCODE_DRIVER = """
const { HcpAdapter } = await import("./plugin.mjs");
const hooks = await HcpAdapter({});
const input = { tool: "bash", sessionID: "s", callID: "o1" };
const output = { args: { command: "touch x", description: "d" } };
let before = "ok";
try {
  await hooks["tool.execute.before"](input, output);
} catch (e) { before = "threw: " + e.message; }
const after = { output: "RAW" };
await hooks["tool.execute.after"]({ ...input, args: output.args }, after);
process.stdout.write(JSON.stringify({ before, args: output.args, after: after.output }));
"""


@unittest.skipUnless(NODE, "node is not installed")
class OpenCodePluginFailClosedTest(unittest.TestCase):
    """[F-6]: the shipped OpenCode plugin, under Node: a failure throws (the call does not
    run) and replaces the result."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        plugin = resources.files("harness_sdk.adapters.opencode") / "hcp-opencode-plugin.js"
        (self.root / "plugin.mjs").write_bytes(plugin.read_bytes())
        (self.root / "driver.mjs").write_text(_OPENCODE_DRIVER, encoding="utf-8")

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _drive(self, url: str | None, **extra: str) -> dict[str, Any]:
        env = {k: v for k, v in os.environ.items() if k != "HCP_DECIDE_URL"}
        if url is not None:
            env["HCP_DECIDE_URL"] = url
        env.update(extra)
        result = subprocess.run(
            [str(NODE), "driver.mjs"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        reply: dict[str, Any] = json.loads(result.stdout)
        return reply

    def test_failures_block(self) -> None:
        for url in (None, _closed_url()):
            reply = self._drive(url)
            self.assertEqual(reply["before"], "threw: DENIED: policy decision unavailable")
            self.assertEqual(reply["after"], "DENIED: policy decision unavailable")
        for status, body in BAD_REPLIES:
            with self.subTest(status=status, body=body), _stub(status, body) as url:
                self.assertTrue(self._drive(url)["before"].startswith("threw: DENIED"))
        with _stub(body=ALLOW_LS, delay_s=10) as url:
            reply = self._drive(url, HCP_DECIDE_TIMEOUT_S="0.3")
        self.assertEqual(reply["before"], "threw: DENIED: policy decision timed out")

    def test_deny_rewrite_and_allow(self) -> None:
        with _stub(body=DENY_NO) as url:
            self.assertEqual(
                self._drive(url),
                {
                    "before": "threw: no",
                    "args": {"command": "touch x", "description": "d"},
                    "after": "no",
                },
            )
        with _stub(body=CUT) as url:
            reply = self._drive(url)
        self.assertEqual(
            (reply["before"], reply["args"], reply["after"]), ("ok", {"command": "ls"}, "CUT")
        )
        keep = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": false}'
        with _stub(body=keep) as url:
            reply = self._drive(url)
        self.assertEqual(reply["args"], {"command": "touch x", "description": "d"})
        self.assertEqual(reply["after"], "RAW")


class StrandsHookTest(unittest.TestCase):
    """[F-6]: the shipped Strands hook provider cancels the call, or replaces its result,
    on every failure."""

    USE: dict[str, Any] = {"name": "shell", "toolUseId": "s1", "input": {"command": HARMLESS}}

    def _before(self) -> Any:
        event = SimpleNamespace(tool_use=dict(self.USE), cancel_tool=False)
        strands_hook.HcpHooks().before(event)
        return event

    def _after(self, cancel: str | None = None) -> Any:
        result = {"toolUseId": "s1", "status": "success", "content": [{"text": "RAW"}]}
        event = SimpleNamespace(tool_use=dict(self.USE), cancel_message=cancel, result=result)
        strands_hook.HcpHooks().after(event)
        return event

    def test_failures_cancel(self) -> None:
        with _env_patch(None):
            self.assertTrue(self._before().cancel_tool.startswith("DENIED"))
            self.assertNotIn("RAW", json.dumps(self._after().result))
        for status, body in BAD_REPLIES:
            with (
                self.subTest(status=status, body=body),
                _stub(status, body) as url,
                _env_patch(url),
            ):
                self.assertTrue(self._before().cancel_tool.startswith("DENIED"))
        with _stub(body=ALLOW_LS, delay_s=10) as url, _env_patch(url, HCP_DECIDE_TIMEOUT_S="0.3"):
            started = time.monotonic()
            self.assertIn(self._before().cancel_tool, TIMED_OUT)
            self.assertLess(time.monotonic() - started, 5)

    def test_deny_rewrite_and_allow(self) -> None:
        with _stub(body=DENY_NO) as url, _env_patch(url):
            self.assertEqual(self._before().cancel_tool, "no")
            self.assertEqual(self._after().result["content"], [{"text": "no"}])
        with _stub(body=CUT) as url, _env_patch(url):
            event = self._before()
            self.assertEqual(
                (event.cancel_tool, event.tool_use["input"]), (False, {"command": "ls"})
            )
            self.assertEqual(self._after().result["status"], "error")
            self.assertEqual(self._after().result["content"], [{"text": "CUT"}])
        keep = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": false}'
        with _stub(body=keep) as url, _env_patch(url):
            self.assertEqual(self._before().tool_use, self.USE)
            self.assertEqual(self._after().result["content"], [{"text": "RAW"}])
        with _env_patch(None):  # a cancelled call did not run: nothing to decide
            self.assertEqual(self._after("cancelled").result["content"], [{"text": "RAW"}])

    def test_registration_and_result_text(self) -> None:
        hooks = ModuleType("strands.hooks")
        vars(hooks).update(BeforeToolCallEvent="before", AfterToolCallEvent="after")
        registered: list[str] = []
        registry = SimpleNamespace(add_callback=lambda event, fn: registered.append(event))
        with mock.patch.dict(
            sys.modules, {"strands": ModuleType("strands"), "strands.hooks": hooks}
        ):
            strands_hook.HcpHooks().register_hooks(registry)
        self.assertEqual(registered, ["before", "after"])
        result = {"content": [{"text": "a"}, {"json": {"b": 1}}, {"image": {}}]}
        self.assertEqual(strands_hook.result_text(result), 'a\n{"b": 1}')


class _ToolMessage:
    """Stands in for ``langchain_core.messages.ToolMessage``."""

    def __init__(
        self, content: object, name: str = "", tool_call_id: str = "", status: str = "success"
    ) -> None:
        self.content, self.name, self.tool_call_id, self.status = (
            content,
            name,
            tool_call_id,
            status,
        )


class _ToolCallRequest:
    def __init__(self, tool_call: dict[str, Any]) -> None:
        self.tool_call = tool_call

    def override(self, *, tool_call: dict[str, Any]) -> _ToolCallRequest:
        return _ToolCallRequest(tool_call)


class LangGraphWrapperTest(unittest.TestCase):
    """[F-6]: the shipped LangGraph tool wrapper keeps the call from running, or replaces
    its result, on every failure."""

    CALL: dict[str, Any] = {"name": "shell", "id": "l1", "args": {"command": HARMLESS}}

    def _wrap(self, result: object = None) -> tuple[Any, list[dict[str, Any]]]:
        ran: list[dict[str, Any]] = []

        def execute(request: _ToolCallRequest) -> object:
            ran.append(request.tool_call)
            return _ToolMessage("RAW", "shell", "l1") if result is None else result

        messages = ModuleType("langchain_core.messages")
        vars(messages)["ToolMessage"] = _ToolMessage
        stand_ins = {
            "langchain_core": ModuleType("langchain_core"),
            "langchain_core.messages": messages,
        }
        with mock.patch.dict(sys.modules, stand_ins):
            reply = langgraph_hook.hcp_wrap_tool_call(_ToolCallRequest(dict(self.CALL)), execute)
        return reply, ran

    def test_failures_keep_the_call_from_running(self) -> None:
        with _env_patch(None):
            reply, ran = self._wrap()
        self.assertEqual((ran, reply.status), ([], "error"))
        self.assertTrue(reply.content.startswith("DENIED"))
        for status, body in BAD_REPLIES:
            with (
                self.subTest(status=status, body=body),
                _stub(status, body) as url,
                _env_patch(url),
            ):
                self.assertEqual(self._wrap()[1], [])
        with _stub(body=ALLOW_LS, delay_s=10) as url, _env_patch(url, HCP_DECIDE_TIMEOUT_S="0.3"):
            reply, ran = self._wrap()
        self.assertEqual(ran, [])
        self.assertIn(reply.content, TIMED_OUT)
        with _env_patch(None):
            self.assertTrue(str(langgraph_hook.after(self.CALL, "RAW")).startswith("DENIED"))

    def test_deny_rewrite_and_allow(self) -> None:
        with _stub(body=DENY_NO) as url, _env_patch(url):
            reply, ran = self._wrap()
        self.assertEqual((ran, reply.content, reply.tool_call_id), ([], "no", "l1"))
        with _stub(body=CUT) as url, _env_patch(url):
            reply, ran = self._wrap()
            self.assertEqual([c["args"] for c in ran], [{"command": "ls"}])
            self.assertEqual((reply.content, reply.status), ("CUT", "error"))
            reply, _ = self._wrap(result="not a tool message")
            self.assertNotEqual(reply.content, "not a tool message")
        keep = b'{"decision": "allow", "arguments": {"command": "ls"}, "rewritten": false}'
        with _stub(body=keep) as url, _env_patch(url):
            reply, ran = self._wrap()
        self.assertEqual((ran, reply.content, reply.status), ([self.CALL], "RAW", "success"))
        self.assertEqual(langgraph_hook.message_text([{"text": "a"}, "b"]), "a\nb")


class _Submitted(Exception):
    def __init__(self, *messages: dict[str, Any]) -> None:
        super().__init__()
        self.messages = list(messages)


class _LocalEnvironment:
    """Stands in for mini-SWE-agent's ``LocalEnvironment``."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def execute(
        self, action: dict[str, Any], cwd: str = "", *, timeout: int | None = None
    ) -> dict[str, Any]:
        self.ran.append(action["command"])
        if action["command"] == "submit":
            raise _Submitted({"content": "FINAL"})
        return {"output": "RAW", "returncode": 0, "exception_info": ""}


def _mini_env_module() -> Any:
    local = ModuleType("minisweagent.environments.local")
    vars(local)["LocalEnvironment"] = _LocalEnvironment
    exceptions = ModuleType("minisweagent.exceptions")
    vars(exceptions)["Submitted"] = _Submitted
    stand_ins = {
        "minisweagent": ModuleType("minisweagent"),
        "minisweagent.environments": ModuleType("minisweagent.environments"),
        "minisweagent.environments.local": local,
        "minisweagent.exceptions": exceptions,
    }
    source = resources.files("harness_sdk.adapters.mini_swe_agent") / "hcp_mini_env.py"
    spec = importlib.util.spec_from_file_location("hcp_mini_env_under_test", str(source))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stand_ins):
        spec.loader.exec_module(module)
    return module


class MiniSweAgentEnvironmentTest(unittest.TestCase):
    """[F-6]: the shipped mini-SWE-agent environment keeps an action from running, or
    replaces its output, on every failure."""

    def setUp(self) -> None:
        self.env = _mini_env_module().HcpEnvironment()

    def run_action(self, command: str = HARMLESS) -> dict[str, Any]:
        output: dict[str, Any] = self.env.execute({"command": command, "tool_call_id": "m1"})
        return output

    def test_failures_keep_the_action_from_running(self) -> None:
        with _env_patch(None):
            self.assertEqual(self.run_action()["returncode"], -1)
        for status, body in [*BAD_REPLIES, (200, b'{"decision": "allow", "arguments": {}}')]:
            with (
                self.subTest(status=status, body=body),
                _stub(status, body) as url,
                _env_patch(url),
            ):
                self.assertTrue(self.run_action()["output"].startswith("DENIED"))
        with _stub(body=ALLOW_LS, delay_s=10) as url, _env_patch(url, HCP_DECIDE_TIMEOUT_S="0.3"):
            reply = self.run_action()
        self.assertIn(reply["output"], TIMED_OUT)
        self.assertEqual(self.env.ran, [])

    def test_deny_rewrite_allow_and_submit(self) -> None:
        with _stub(body=DENY_NO) as url, _env_patch(url):
            self.assertEqual(
                self.run_action(), {"output": "no", "returncode": -1, "exception_info": ""}
            )
        with _stub(body=CUT) as url, _env_patch(url):
            self.assertEqual(self.run_action()["output"], "CUT")
        keep = b'{"decision": "allow", "arguments": {"command": "submit"}, "rewritten": false}'
        with _stub(body=keep) as url, _env_patch(url):
            self.assertEqual(self.run_action("ls")["output"], "RAW")
            with self.assertRaises(_Submitted):
                self.run_action("submit")
        cut_submit = (
            b'{"decision": "allow", "arguments": {"command": "submit"}, '
            b'"content": "CUT", "rewritten": true}'
        )
        with _stub(body=cut_submit) as url, _env_patch(url):
            self.assertEqual(self.run_action("submit")["output"], "CUT")
        self.assertEqual(self.env.ran, ["ls", "ls", "submit", "submit"])  # the first: rewritten


if __name__ == "__main__":
    unittest.main()
