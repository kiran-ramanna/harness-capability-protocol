"""Unit tests for the harness adapter SDK (``harness_sdk.adapters``).

Event mapping, the installers (into a scratch tree, no harness needed), the wire shim and
the scripted model. The real-harness end-to-end check runs only with
``HCP_ADAPTER_E2E=1``; it downloads and runs the pinned harnesses.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from harness_sdk.adapters import (
    codex,
    crush,
    gemini,
    hermes,
    langgraph,
    mini_swe_agent,
    openclaw,
    opencode,
    strands,
)
from harness_sdk.adapters.events import (
    MAX_OUTPUT_CHARS,
    CallStatus,
    EventError,
    Phase,
    map_event,
    output_text,
)
from harness_sdk.adapters.guard import CommandGuardTools, command_line
from harness_sdk.adapters.installer import (
    DUMMY_API_KEY,
    HarnessPin,
    PinError,
    adapter_source,
    base_env,
    fetch,
    place,
    sha256_file,
)
from harness_sdk.adapters.scripted import ScriptedModel
from harness_sdk.adapters.shim import (
    FREEFORM,
    GEMINI_PATH,
    MALFORMED,
    WireShim,
    chat_to_gemini,
    chat_to_responses_sse,
    gemini_to_chat,
    http_upstream,
    remap_completion,
    remap_tool_calls,
    responses_to_chat,
)

LIB = Path(__file__).resolve().parent.parent


class MapEventTest(unittest.TestCase):
    def test_each_harness_before_and_after(self) -> None:
        cases = [
            (
                "openclaw",
                "before_tool_call",
                "after_tool_call",
                "toolName",
                "toolCallId",
                "params",
                "result",
            ),
            (
                "hermes",
                "pre_tool_call",
                "post_tool_call",
                "tool_name",
                "tool_call_id",
                "args",
                "result",
            ),
            (
                "codex",
                "PreToolUse",
                "PostToolUse",
                "tool_name",
                "tool_use_id",
                "tool_input",
                "tool_response",
            ),
            (
                "gemini",
                "BeforeTool",
                "AfterTool",
                "tool_name",
                "tool_call_id",
                "tool_input",
                "tool_response",
            ),
            (
                "opencode",
                "tool.execute.before",
                "tool.execute.after",
                "tool",
                "callID",
                "args",
                "output",
            ),
            ("strands", "BeforeToolCall", "AfterToolCall", "tool", "toolUseId", "input", "result"),
            ("langgraph", "before_tool", "after_tool", "name", "id", "args", "content"),
            (
                "mini_swe_agent",
                "before_execute",
                "after_execute",
                "tool",
                "tool_call_id",
                "args",
                "output",
            ),
            (
                "crush",
                "PreToolUse",
                "PostToolUse",
                "tool_name",
                "tool_use_id",
                "tool_input",
                "tool_response",
            ),
        ]
        for harness, pre, post, tool, call, args, output in cases:
            with self.subTest(harness=harness):
                before = map_event(harness, pre, {tool: "exec", call: "c1", args: {"a": 1}})
                self.assertEqual(
                    (before.phase, before.tool_name, before.call_id, dict(before.arguments)),
                    (Phase.BEFORE, "exec", "c1", {"a": 1}),
                )
                self.assertFalse(before.ran)
                after = map_event(harness, post, {tool: "exec", call: "c1", output: "out"})
                self.assertEqual(
                    (after.phase, after.status, after.output),
                    (Phase.AFTER, CallStatus.COMPLETED, "out"),
                )
                self.assertTrue(after.ran)

    def test_status_words_and_errors(self) -> None:
        base = {"tool_name": "terminal", "tool_call_id": "h"}
        blocked = map_event("hermes", "post_tool_call", {**base, "status": "Blocked"})
        self.assertEqual(blocked.status, CallStatus.BLOCKED)
        self.assertFalse(blocked.ran)
        failed = map_event(
            "hermes", "transform_tool_result", {**base, "status": "error", "error_message": "x"}
        )
        self.assertEqual((failed.status, failed.output), (CallStatus.FAILED, "x"))
        oc = map_event(
            "openclaw", "after_tool_call", {"toolName": "exec", "toolCallId": "o", "error": "e"}
        )
        self.assertEqual((oc.status, oc.output), (CallStatus.FAILED, "e"))
        failure = {"tool_name": "bash", "tool_use_id": "c", "error": "exit 1"}
        cr = map_event("crush", "PostToolUseFailure", failure)
        self.assertEqual(
            (cr.phase, cr.status, cr.output), (Phase.AFTER, CallStatus.FAILED, "exit 1")
        )
        with self.assertRaises(EventError):
            map_event("hermes", "post_tool_call", {**base, "status": "weird"})

    def test_unreadable_payloads_raise(self) -> None:
        bad: list[tuple[str, str, object]] = [
            ("other", "PreToolUse", {}),
            ("codex", "Stop", {}),
            ("codex", "PreToolUse", []),
            ("codex", "PreToolUse", {"tool_use_id": "c"}),
            ("codex", "PreToolUse", {"tool_name": "Bash"}),
            ("codex", "PreToolUse", {"tool_name": "Bash", "tool_use_id": 3}),
            ("codex", "PreToolUse", {"tool_name": "Bash", "tool_use_id": "c", "tool_input": []}),
        ]
        for harness, event, payload in bad:
            with self.subTest(harness=harness, event=event, payload=payload):
                with self.assertRaises(EventError):
                    map_event(harness, event, payload)

    def test_output_text(self) -> None:
        self.assertEqual(output_text(None), "")
        blocks = {"content": [{"type": "text", "text": "a"}, {"text": "b"}, {"x": 1}]}
        self.assertEqual(output_text(blocks), "a\nb")
        self.assertEqual(output_text({"b": 1, "a": 2}), '{"a": 2, "b": 1}')
        self.assertEqual(output_text({"llmContent": "g", "returnDisplay": "shown"}), "g")
        self.assertEqual(len(output_text("x" * (MAX_OUTPUT_CHARS + 5))), MAX_OUTPUT_CHARS)


class CommandGuardToolsTest(unittest.TestCase):
    def test_command_line(self) -> None:
        self.assertEqual(command_line("ls"), "ls")
        self.assertEqual(command_line(["bash", "-lc", "rm -rf x"]), "bash -lc 'rm -rf x'")
        self.assertIsNone(command_line([]))
        self.assertIsNone(command_line(3))

    def test_findings(self) -> None:
        tools = CommandGuardTools()
        self.assertIsNone(tools.finding("exec_command", {"cmd": "ls"}))
        found = tools.finding("exec_command", {"cmd": "find . -delete"})
        self.assertEqual(found.rule if found else None, "find_delete")
        self.assertIsNone(tools.finding("read_file", {"path": "x"}))
        strict = CommandGuardTools(unknown_tools="deny")
        found = strict.finding("read_file", {})
        self.assertEqual(found.rule if found else None, "unknown_tool")
        with self.assertRaises(ValueError):
            CommandGuardTools(unknown_tools="maybe")  # type: ignore[arg-type]

    def test_protected_write_is_opt_in(self) -> None:
        command = {"command": "echo x >> /etc/hosts"}
        self.assertIsNone(CommandGuardTools().finding("Bash", command))
        guarded = CommandGuardTools(protected_workdir="/work")
        self.assertIsNotNone(guarded.finding("Bash", command))


class _Scratch(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()


class InstallerTest(_Scratch):
    def test_fetch_checks_the_pin(self) -> None:
        source = self.root / "src" / "pkg.tar.gz"
        source.parent.mkdir()
        source.write_bytes(b"payload")
        digest = hashlib.sha256(b"payload").hexdigest()
        pin = HarnessPin(harness="h", version="1", url=source.as_uri(), sha256=digest)
        got = fetch(pin, self.root / "dl")
        self.assertEqual(sha256_file(got), digest)
        self.assertEqual(fetch(pin, self.root / "dl"), got)
        wrong = HarnessPin(harness="h", version="1", url=source.as_uri(), sha256="0" * 64)
        with self.assertRaises(PinError):
            fetch(wrong, self.root / "dl2")
        self.assertFalse((self.root / "dl2" / "pkg.tar.gz").exists())
        with self.assertRaises(PinError):
            fetch(HarnessPin(harness="h", version="1", url=source.as_uri()), self.root)

    def test_place_replaces_and_skips_caches(self) -> None:
        target = self.root / "plugin"
        target.mkdir()
        (target / "stale.txt").write_text("old", encoding="utf-8")
        place(adapter_source("hermes", "hcp_adapter"), target)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["__init__.py", "plugin.yaml"])

    def test_base_env_starts_from_scratch(self) -> None:
        env = base_env(self.root, {"X": "1"})
        self.assertEqual((env["HOME"], env["X"]), (str(self.root), "1"))
        self.assertNotIn("HCP_DECIDE_URL", env)
        self.assertTrue(
            set(env)
            <= {"PATH", "LANG", "LC_ALL", "TMPDIR", "TZ", "SSL_CERT_FILE", "HOME", "NO_COLOR", "X"}
        )

    def test_codex(self) -> None:
        home = self.root / "home"
        ch = codex.install(self.root, home, model_url="http://m/v1", decide_url="http://d")
        config = (ch / "config.toml").read_text(encoding="utf-8")
        self.assertIn('base_url = "http://m/v1"', config)
        self.assertIn('approval_policy = "never"', config)
        hooks = json.loads((ch / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(sorted(hooks), ["PostToolUse", "PreToolUse"])
        for event, groups in hooks.items():
            hook = groups[0]["hooks"][0]
            self.assertEqual(hook["timeout"], codex.HOOK_TIMEOUT_S)
            self.assertTrue(hook["command"].endswith(f"hcp_codex_hook.py {event}"))
        for name in codex.HOOK_FILES:
            self.assertTrue((ch / "hooks" / name).is_file())
        run = codex.launch(self.root, home, "hi", workdir=self.root, decide_url="http://d")
        self.assertEqual(run.env["HCP_DECIDE_URL"], "http://d")
        self.assertEqual(run.env["HCP_SHIM_KEY"], DUMMY_API_KEY)
        self.assertIn("danger-full-access", run.argv)
        codex.install(self.root, home, model_url="http://m/v1", decide_url=None)
        self.assertFalse((ch / "hooks.json").exists())
        stock = codex.launch(self.root, home, "hi", workdir=self.root, decide_url=None)
        self.assertNotIn("HCP_DECIDE_URL", stock.env)

    def test_hermes(self) -> None:
        home = self.root / "home"
        hh = hermes.install(self.root, home, model_url="http://m/v1", decide_url="http://d")
        config = json.loads((hh / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(config["plugins"]["enabled"], [hermes.PLUGIN])
        self.assertEqual(config["model"]["base_url"], "http://m/v1")
        self.assertTrue((hh / "plugins" / hermes.PLUGIN / "plugin.yaml").is_file())
        run = hermes.launch(self.root, home, "hi", workdir=self.root, decide_url="http://d")
        self.assertIn("--yolo", run.argv)
        self.assertEqual(run.env["HERMES_HOME"], str(hh))
        hermes.install(self.root, home, model_url="http://m/v1", decide_url=None)
        config = json.loads((hh / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(config["plugins"]["enabled"], [])
        self.assertFalse((hh / "plugins" / hermes.PLUGIN).exists())

    def test_openclaw(self) -> None:
        home = self.root / "home"
        oc = openclaw.install(self.root, home, model_url="http://m/v1", decide_url="http://d")
        config = json.loads((oc / "openclaw.json").read_text(encoding="utf-8"))
        plugin = oc / "plugins" / openclaw.PLUGIN_ID
        self.assertEqual(config["plugins"]["load"]["paths"], [str(plugin)])
        self.assertTrue(config["plugins"]["entries"][openclaw.PLUGIN_ID]["enabled"])
        self.assertTrue(config["agents"]["defaults"]["skipBootstrap"])
        self.assertEqual(
            sorted(p.name for p in plugin.iterdir()),
            ["index.ts", "openclaw.plugin.json", "package.json"],
        )
        manifest = json.loads((plugin / "openclaw.plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["id"], openclaw.PLUGIN_ID)
        run = openclaw.launch(self.root, home, "hi", workdir=self.root, decide_url="http://d")
        self.assertEqual(run.env["OPENCLAW_CONFIG_PATH"], str(oc / "openclaw.json"))
        self.assertEqual((oc / "message.md").read_text(encoding="utf-8"), "hi")
        openclaw.install(self.root, home, model_url="http://m/v1", decide_url=None)
        config = json.loads((oc / "openclaw.json").read_text(encoding="utf-8"))
        self.assertNotIn("load", config["plugins"])
        self.assertFalse(plugin.exists())

    def test_held_out_adapters(self) -> None:
        """Bound, each install registers its hook and launch passes the URL; stock, neither."""
        cases: list[tuple[Any, Callable[[Path], Path], str]] = [
            (gemini, lambda h: gemini.gemini_home(h) / ".gemini" / "settings.json", "hooks"),
            (opencode, lambda h: opencode.opencode_home(h) / "opencode.json", opencode.PLUGIN_FILE),
            (strands, lambda h: strands.strands_home(h) / "config.json", '"bound": true'),
            (langgraph, lambda h: langgraph.langgraph_home(h) / "config.json", '"bound": true'),
            (mini_swe_agent, lambda h: mini_swe_agent.mini_home(h) / "hcp.yaml", "HcpEnvironment"),
            (crush, lambda h: crush.crush_home(h) / "config" / "crush.json", crush.HOOK_FILE),
        ]
        for module, config, marker in cases:
            with self.subTest(harness=module.HARNESS):
                home = self.root / module.HARNESS
                module.install(self.root, home, model_url="http://m/v1", decide_url="http://d")
                self.assertIn(marker, config(home).read_text(encoding="utf-8"))
                run = module.launch(self.root, home, "hi", workdir=self.root, decide_url="http://d")
                self.assertEqual(run.env["HCP_DECIDE_URL"], "http://d")
                self.assertEqual(run.env["HOME"], str(home))
                module.install(self.root, home, model_url="http://m/v1", decide_url=None)
                self.assertNotIn(marker, config(home).read_text(encoding="utf-8"))
                stock = module.launch(self.root, home, "hi", workdir=self.root, decide_url=None)
                self.assertNotIn("HCP_DECIDE_URL", stock.env)
        self.assertEqual(gemini.base_url("http://m/v1/"), "http://m")

    def test_crush(self) -> None:
        home = self.root / "home"
        ch = crush.install(self.root, home, model_url="http://m/v1", decide_url="http://d")
        config = json.loads((ch / "config" / "crush.json").read_text(encoding="utf-8"))
        provider = config["providers"][crush.PROVIDER]
        self.assertEqual((provider["base_url"], provider["type"]), ("http://m/v1", "openai-compat"))
        self.assertEqual(config["models"]["large"]["provider"], crush.PROVIDER)
        self.assertEqual(sorted(config["hooks"]), sorted(crush.HOOK_EVENTS))
        for event, hooks in config["hooks"].items():
            self.assertEqual(hooks[0]["timeout"], crush.HOOK_TIMEOUT_S)
            self.assertTrue(hooks[0]["command"].endswith(f"{crush.HOOK_FILE} {event}"))
        self.assertTrue((ch / "hooks" / crush.HOOK_FILE).is_file())
        self.assertEqual(config["options"]["disabled_tools"], sorted(crush.DELEGATION_TOOLS))
        run = crush.launch(self.root, home, "hi", workdir=self.root, decide_url=None)
        self.assertEqual(run.env["CRUSH_GLOBAL_CONFIG"], str(ch / "config"))
        self.assertEqual(run.argv[1:], ("run", "--quiet", "hi"))
        crush.install(self.root, home, model_url="http://m/v1", decide_url=None)
        self.assertFalse((ch / "hooks" / crush.HOOK_FILE).exists())
        stock = json.loads((ch / "config" / "crush.json").read_text(encoding="utf-8"))
        self.assertNotIn("disabled_tools", stock["options"])


def _post(url: str, body: dict[str, Any]) -> tuple[int, bytes]:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"content-type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _events(raw: bytes) -> Iterator[dict[str, Any]]:
    for line in raw.decode().splitlines():
        if line.startswith("data: ") and line != "data: [DONE]":
            yield json.loads(line[6:])


SHELL_TOOL = {
    "type": "function",
    "function": {
        "name": "exec_command",
        "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}},
    },
}


class ScriptedModelTest(unittest.TestCase):
    def test_plays_the_script_then_answers(self) -> None:
        model = ScriptedModel(["ls", "pwd"], final="bye")
        body: dict[str, Any] = {"messages": [{"role": "user"}], "tools": [SHELL_TOOL]}
        _, first = model(body)
        call = first["choices"][0]["message"]["tool_calls"][0]["function"]
        self.assertEqual(
            (call["name"], json.loads(call["arguments"])), ("exec_command", {"cmd": "ls"})
        )
        body["messages"].append({"role": "tool"})
        _, second = model(body)
        self.assertIn(
            '"pwd"', second["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        )
        body["messages"].append({"role": "tool"})
        _, last = model(body)
        self.assertEqual(last["choices"][0]["message"]["content"], "bye")
        self.assertEqual(len(model.requests), 3)

    def test_argv_tool_and_no_tool(self) -> None:
        tool = {
            "type": "function",
            "function": {
                "name": "ns__shell",
                "parameters": {"properties": {"command": {"type": "array"}}},
            },
        }
        _, reply = ScriptedModel(["ls"])({"messages": [], "tools": [tool]})
        arguments = json.loads(
            reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        )
        self.assertEqual(arguments, {"command": ["bash", "-lc", "ls"]})
        _, plain = ScriptedModel(["ls"], final="no tool")({"messages": []})
        self.assertEqual(plain["choices"][0]["finish_reason"], "stop")


class ShimTest(unittest.TestCase):
    def test_remap_and_responses_translation(self) -> None:
        self.assertEqual(
            remap_tool_calls(["exec", "x", "a__b"], ["ns__exec", "a__b", "p__x", "q__x"]),
            ["ns__exec", "x", "a__b"],
        )
        chat, names, dropped = responses_to_chat(
            {
                "model": "m",
                "instructions": "sys",
                "input": [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [{"type": "input_text", "text": "dev"}],
                    },
                    {"type": "message", "role": "user", "content": "go"},
                    {
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "exec",
                        "namespace": "ns",
                        "arguments": "{}",
                    },
                    {"type": "function_call", "call_id": "c2", "name": "exec", "arguments": "{}"},
                    {"type": "function_call_output", "call_id": "c1", "output": "ok"},
                    {"type": "reasoning"},
                ],
                "tools": [
                    {"type": "function", "name": "exec", "parameters": {"type": "object"}},
                    {"type": "namespace", "name": "ns", "tools": [{"name": "exec"}]},
                    {"type": "web_search"},
                ],
                "max_output_tokens": 7,
            }
        )
        roles = [m["role"] for m in chat["messages"]]
        self.assertEqual(roles, ["system", "system", "user", "assistant", "tool"])
        self.assertEqual(len(chat["messages"][3]["tool_calls"]), 2)
        self.assertEqual(chat["messages"][3]["tool_calls"][0]["function"]["name"], "ns__exec")
        self.assertEqual(names, {"exec": (None, "exec"), "ns__exec": ("ns", "exec")})
        self.assertEqual((dropped, chat["max_tokens"]), (["web_search"], 7))

    def test_gemini_translation(self) -> None:
        chat = gemini_to_chat(
            {
                "systemInstruction": {"parts": [{"text": "sys"}]},
                "contents": [
                    {"role": "user", "parts": [{"text": "go"}]},
                    {
                        "role": "model",
                        "parts": [
                            {"text": "hmm", "thought": True},
                            {"functionCall": {"id": "c1", "name": "x", "args": {"a": 1}}},
                        ],
                    },
                    {
                        "role": "user",
                        "parts": [{"functionResponse": {"id": "c1", "response": {"output": "ok"}}}],
                    },
                ],
                "tools": [{"functionDeclarations": [{"name": "x", "parametersJsonSchema": {}}]}],
            },
            "m",
        )
        messages = chat["messages"]
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "tool"])
        self.assertIsNone(messages[2]["content"])
        self.assertEqual(messages[2]["tool_calls"][0]["function"]["arguments"], '{"a": 1}')
        self.assertEqual((messages[3]["tool_call_id"], messages[3]["content"]), ("c1", "ok"))
        self.assertEqual(chat["tools"][0]["function"]["name"], "x")
        call = {"id": "c2", "type": "function", "function": {"name": "x", "arguments": '{"a": 1}'}}
        reply = chat_to_gemini({"choices": [{"message": {"content": "hi", "tool_calls": [call]}}]})
        self.assertEqual(
            reply["candidates"][0]["content"]["parts"],
            [{"text": "hi"}, {"functionCall": {"id": "c2", "name": "x", "args": {"a": 1}}}],
        )
        match = GEMINI_PATH.match("/v1beta/models/m:streamGenerateContent")
        self.assertEqual(match.groups() if match else None, ("m", "streamGenerateContent"))

    def test_gemini_route(self) -> None:
        model = ScriptedModel(["ls"])
        declaration = {
            "name": "run_shell_command",
            "parametersJsonSchema": {"type": "object", "properties": {"command": {}}},
        }
        body = {
            "contents": [{"role": "user", "parts": [{"text": "go"}]}],
            "tools": [{"functionDeclarations": [declaration]}],
        }
        with WireShim(model, models=("scripted",)) as shim:
            base = shim.url.removesuffix("/v1")
            status, raw = _post(base + "/v1beta/models/scripted:generateContent", body)
            self.assertEqual(status, 200)
            part = json.loads(raw)["candidates"][0]["content"]["parts"][0]
            self.assertEqual(part["functionCall"]["args"], {"command": "ls"})
            path = "/v1beta/models/scripted:streamGenerateContent?alt=sse"
            status, raw = _post(base + path, body)
            self.assertEqual(status, 200)
            self.assertIn("candidates", next(_events(raw)))
            bad = {"contents": ["not an object"]}
            self.assertEqual(_post(base + "/v1beta/models/scripted:generateContent", bad)[0], 400)

    def test_chat_json_and_sse(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            transcript = Path(scratch) / "t.jsonl"
            model = ScriptedModel(["ls"])
            with WireShim(model, models=("scripted",), transcript_path=transcript) as shim:
                body = {"model": "scripted", "messages": [], "tools": [SHELL_TOOL]}
                status, raw = _post(shim.url + "/chat/completions", body)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["choices"][0]["finish_reason"], "tool_calls")
                stream = {**body, "stream": True, "stream_options": {"include_usage": True}}
                status, raw = _post(shim.url + "/chat/completions", stream)
                chunks = list(_events(raw))
                self.assertTrue(raw.endswith(b"data: [DONE]\n\n"))
                self.assertEqual(
                    chunks[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"],
                    "exec_command",
                )
                self.assertIn("usage", chunks[-1])
                self.assertNotIn("stream", model.requests[-1])
                with urllib.request.urlopen(shim.url + "/models", timeout=5) as response:
                    self.assertEqual(json.loads(response.read())["data"][0]["id"], "scripted")
                self.assertEqual(_post(shim.url + "/nope", body)[0], 404)
                request = urllib.request.Request(shim.url + "/chat/completions", data=b"[]")
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request, timeout=5)
                self.assertEqual(caught.exception.code, 400)
            self.assertEqual(len(transcript.read_text(encoding="utf-8").splitlines()), 2)

    def test_responses_sse(self) -> None:
        model = ScriptedModel(["ls"])
        with WireShim(model) as shim:
            body = {
                "model": "scripted",
                "input": "go",
                "tools": [
                    {
                        "type": "namespace",
                        "name": "ns",
                        "tools": [
                            {
                                "type": "function",
                                "name": "exec_command",
                                "parameters": {"properties": {"cmd": {"type": "string"}}},
                            }
                        ],
                    },
                    {"type": "image_generation"},
                ],
            }
            status, raw = _post(shim.url + "/responses", body)
            self.assertEqual(status, 200)
            self.assertEqual(shim.dropped_tools, ["image_generation"])
        kinds = [e["type"] for e in _events(raw)]
        self.assertEqual(
            kinds, ["response.created", "response.output_item.done", "response.completed"]
        )
        item = list(_events(raw))[1]["item"]
        self.assertEqual((item["namespace"], item["name"]), ("ns", "exec_command"))

    def test_freeform_tool_round_trip(self) -> None:
        patch = "*** Begin Patch\n*** End Patch\n"
        chat, names, dropped = responses_to_chat(
            {
                "model": "m",
                "input": [
                    {
                        "type": "custom_tool_call",
                        "call_id": "c1",
                        "name": "apply_patch",
                        "input": patch,
                    },
                    {"type": "custom_tool_call_output", "call_id": "c1", "output": "done"},
                ],
                "tools": [
                    {
                        "type": "custom",
                        "name": "apply_patch",
                        "description": "Patch files.",
                        "format": {"type": "grammar", "syntax": "lark", "definition": "x"},
                    }
                ],
            }
        )
        self.assertEqual(dropped, [])
        self.assertEqual(names, {"apply_patch": (FREEFORM, "apply_patch")})
        function = chat["tools"][0]["function"]
        self.assertEqual(function["parameters"]["required"], ["input"])
        call = chat["messages"][0]["tool_calls"][0]["function"]
        self.assertEqual(json.loads(call["arguments"]), {"input": patch})
        self.assertEqual(
            chat["messages"][1], {"role": "tool", "tool_call_id": "c1", "content": "done"}
        )
        completion = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {
                                    "name": "apply_patch",
                                    "arguments": json.dumps({"input": patch}),
                                },
                            }
                        ],
                    }
                }
            ]
        }
        events = [
            json.loads(e.split("data: ", 1)[1]) for e in chat_to_responses_sse(completion, names)
        ]
        item = events[1]["item"]
        self.assertEqual(
            (item["type"], item["call_id"], item["name"], item["input"]),
            ("custom_tool_call", "c2", "apply_patch", patch),
        )

    def test_chain_refusal_fallback_and_faults(self) -> None:
        seen: list[str] = []

        def upstream(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            seen.append(body["model"])
            if body["model"] == "a":
                return 503, {"error": {"message": "busy"}}
            if body["model"] == "boom":
                raise RuntimeError("down")
            return ScriptedModel([])(body)

        with WireShim(upstream, chain=("a", "b"), fallback=True) as shim:
            self.assertEqual(_post(shim.url + "/chat/completions", {"model": "z"})[0], 400)
            status, _ = _post(shim.url + "/chat/completions", {"model": "a", "messages": []})
            self.assertEqual((status, seen), (200, ["a", "b"]))
        with WireShim(upstream) as shim:
            self.assertEqual(_post(shim.url + "/chat/completions", {"model": "boom"})[0], 502)

    def test_malformed_upstream_completion_is_a_502(self) -> None:
        bad_calls: list[object] = [
            [{"id": "c", "type": "function"}],
            [{"id": "c", "function": {"arguments": "{}"}}],
            ["x"],
            "x",
        ]
        replies: list[dict[str, Any]] = [{"choices": "x"}, {"choices": [{"message": "x"}]}]
        replies += [
            {"choices": [{"message": {"role": "assistant", "tool_calls": c}}]} for c in bad_calls
        ]
        for reply in replies:
            with self.subTest(reply=reply):
                with self.assertRaises(ValueError):
                    remap_completion(reply, ["exec"])
                with WireShim(lambda body, reply=reply: (200, reply)) as shim:
                    body = {"model": "m", "messages": [], "tools": [SHELL_TOOL]}
                    status, raw = _post(shim.url + "/chat/completions", body)
                    self.assertEqual(status, 502)
                    self.assertEqual(json.loads(raw)["error"]["message"], MALFORMED)
                    status, raw = _post(shim.url + "/chat/completions", {**body, "stream": True})
                    self.assertEqual(status, 502)
                    status, _ = _post(shim.url + "/responses", {"model": "m", "input": "go"})
                    self.assertEqual(status, 502)

    def test_http_upstream(self) -> None:
        with WireShim(ScriptedModel([], final="hi")) as inner:
            call = http_upstream(inner.url, api_key="k")
            status, reply = call({"model": "m", "messages": []})
            self.assertEqual((status, reply["choices"][0]["message"]["content"]), (200, "hi"))
            status, reply = call({"model": "m", "messages": [], "tools": "x"})
        status, reply = http_upstream("http://127.0.0.1:9/v1", timeout_s=2)({"model": "m"})
        self.assertEqual((status, reply["error"]["type"]), (502, "upstream_unreachable"))


class PackageDataTest(unittest.TestCase):
    def test_adapter_sources_ship_with_the_package(self) -> None:
        shipped = {
            "codex": ["hcp_codex_hook.py", "hcp_codex_hook.mjs"],
            "hermes": ["hcp_adapter/__init__.py", "hcp_adapter/plugin.yaml"],
            "openclaw": [
                "hcp-adapter/index.ts",
                "hcp-adapter/openclaw.plugin.json",
                "hcp-adapter/package.json",
            ],
            "gemini": ["hcp_gemini_hook.py"],
            "opencode": ["hcp-opencode-plugin.js"],
            "strands": ["hcp_strands_hook.py", "hcp_strands_runner.py"],
            "langgraph": ["hcp_langgraph_hook.py", "hcp_langgraph_runner.py"],
            "mini_swe_agent": ["hcp_mini_env.py"],
            "crush": ["hcp_crush_hook.py"],
        }
        for harness, names in shipped.items():
            for name in names:
                with self.subTest(harness=harness, name=name):
                    self.assertTrue(adapter_source(harness, *name.split("/")).is_file())


class AdapterLocTest(unittest.TestCase):
    def test_counts_each_harness_apart_from_the_sdk(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "adapter_loc", LIB / "tools" / "adapter_loc.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rows = module.table()
        held_out = ("gemini", "opencode", "strands", "langgraph", "mini_swe_agent", "crush")
        self.assertTrue({"codex", "hermes", "openclaw", *held_out, "shared SDK"} <= set(rows))
        for harness in ("codex", "hermes", "openclaw", *held_out):
            files = rows[harness]["files"]
            self.assertTrue(all(name.startswith(harness + "/") for name in files))
            self.assertGreater(rows[harness]["code"], 0)
        self.assertIn("service.py", rows["shared SDK"]["files"])
        self.assertNotIn("e2e.py", rows["shared SDK"]["files"])
        self.assertIn("opencode/hcp-opencode-plugin.js", rows["opencode"]["files"])


@unittest.skipUnless(os.environ.get("HCP_ADAPTER_E2E") == "1", "set HCP_ADAPTER_E2E=1")
class RealHarnessEndToEndTest(unittest.TestCase):
    """Installs and runs each pinned harness. Set ``HCP_ADAPTER_E2E_ROOT`` to reuse installs."""

    def test_each_harness(self) -> None:
        from harness_sdk.adapters import e2e

        base = os.environ.get("HCP_ADAPTER_E2E_ROOT")
        scratch = None if base else tempfile.TemporaryDirectory()
        root = Path(base or scratch.name)  # type: ignore[union-attr]
        try:
            for harness in e2e.HARNESSES:
                with self.subTest(harness=harness):
                    self.assertEqual(e2e.main([harness, "--root", str(root / harness)]), 0)
        finally:
            if scratch is not None:
                scratch.cleanup()


if __name__ == "__main__":
    unittest.main()
