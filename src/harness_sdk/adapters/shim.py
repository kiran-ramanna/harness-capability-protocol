"""The OpenAI-compatible wire shim at a harness's model-call boundary.

Harnesses speak streaming chat completions (OpenClaw, Hermes), the streaming Responses
API (Codex) or the Gemini API's ``generateContent`` and ``streamGenerateContent`` (Gemini
CLI). The shim serves all three on loopback and turns each request into one
non-streaming chat completion for an *upstream*: any callable from a chat request to
``(status, completion)``. :func:`http_upstream` forwards to an OpenAI-compatible
endpoint; :class:`~harness_sdk.adapters.scripted.ScriptedModel` answers from a script.

On the way back it re-maps tool names (a bare ``name`` returned for an offered
``ns__name`` becomes the offered name) and renders the completion as chat-completion or
Responses server-sent events. A freeform (``custom``) Responses tool reaches the upstream
as a function with one string argument, ``input``, and a call to it goes back as a
``custom_tool_call``. With a declared ``chain`` it refuses a model outside the chain (400)
and, with ``fallback=True``, walks the chain on a retriable status for a harness that has
no model fallback of its own. Every upstream call can be appended to a JSONL transcript.
Standard library only.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: Upstream statuses after which ``fallback=True`` tries the next model in the chain.
RETRIABLE = frozenset({429, 500, 502, 503, 504})

#: A chat request (non-streaming) to ``(HTTP status, completion or error body)``.
Upstream = Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]

_CHAT_DROP = frozenset({"stream", "stream_options"})
#: The namespace :func:`responses_to_chat` records for a freeform (``custom``) Responses
#: tool. The chat upstream sees it as a function with one string argument, ``input``, and
#: a call to it goes back to the harness as a ``custom_tool_call``.
FREEFORM = ""
_MAX_BODY_BYTES = 32 * 1024 * 1024


#: The error message for an upstream completion the shim cannot relay.
MALFORMED = "upstream returned a malformed completion"


def error_body(message: str, kind: str, code: object) -> dict[str, Any]:
    return {"error": {"message": message, "type": kind, "code": code}}


def http_upstream(base_url: str, api_key: str = "", timeout_s: float = 600.0) -> Upstream:
    """An upstream that posts to ``{base_url}/chat/completions``."""
    url = base_url.rstrip("/") + "/chat/completions"

    def call(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        headers = {"content-type": "application/json"}
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            url, data=json.dumps(body).encode(), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        except (OSError, ValueError) as error:
            return 502, error_body(
                f"upstream unreachable: {type(error).__name__}", "upstream_unreachable", 502
            )
        try:
            reply = json.loads(raw)
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            return 502, error_body("upstream returned a non-JSON body", "bad_upstream", 502)
        return status, reply

    return call


def remap_tool_calls(names: Sequence[str], offered: Sequence[str]) -> list[str]:
    """Map each name to the unique offered name ending in ``__<name>``; else keep it."""
    out = []
    for name in names:
        if name in offered:
            out.append(name)
            continue
        hits = [o for o in offered if o.endswith("__" + name)]
        out.append(hits[0] if len(hits) == 1 else name)
    return out


def offered_tools(body: Mapping[str, Any]) -> list[str]:
    """The function names a chat request offers."""
    names = []
    for tool in body.get("tools") or ():
        function = tool.get("function") if isinstance(tool, Mapping) else None
        if isinstance(function, Mapping) and isinstance(function.get("name"), str):
            names.append(function["name"])
    return names


def _well_formed_call(call: object) -> bool:
    function = call.get("function") if isinstance(call, Mapping) else None
    return isinstance(function, dict) and isinstance(function.get("name"), str)


def remap_completion(completion: dict[str, Any], offered: Sequence[str]) -> dict[str, Any]:
    """Map each tool call's name back to an offered tool. Raises ``ValueError`` when the
    completion or one of its tool calls is malformed; the shim answers that with a 502."""
    choices = completion.get("choices") or []
    if not isinstance(choices, list):
        raise ValueError("choices is not a list")
    for choice in choices:
        message = (choice.get("message") if isinstance(choice, Mapping) else None) or {}
        if not isinstance(message, Mapping):
            raise ValueError("choice message is not an object")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list) or not all(_well_formed_call(c) for c in calls):
            raise ValueError("malformed tool call")
        names = remap_tool_calls([str(c["function"]["name"]) for c in calls], offered)
        for call, name in zip(calls, names, strict=True):
            call["function"]["name"] = name
    return completion


def _text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content if isinstance(content, list) else ():
        if isinstance(part, Mapping) and part.get("type") in ("input_text", "output_text", "text"):
            parts.append(str(part.get("text") or ""))
    return "".join(parts)


def responses_to_chat(
    body: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, tuple[str | None, str]], list[str]]:
    """A Responses request as ``(chat request, chat tool name -> (namespace, name),
    dropped hosted-tool types)``."""
    messages: list[dict[str, Any]] = []
    if body.get("instructions"):
        messages.append({"role": "system", "content": body["instructions"]})
    items = body.get("input")
    if isinstance(items, str):
        items = [{"type": "message", "role": "user", "content": items}]
    for item in items or ():
        kind = item.get("type", "message")
        if kind == "message":
            role = {"developer": "system"}.get(item.get("role"), item.get("role") or "user")
            messages.append({"role": role, "content": _text_of(item.get("content"))})
        elif kind == "function_call":
            name = f"{item['namespace']}__{item['name']}" if item.get("namespace") else item["name"]
            call = {
                "id": item["call_id"],
                "type": "function",
                "function": {"name": name, "arguments": item.get("arguments") or "{}"},
            }
            last = messages[-1] if messages else None
            if last is not None and last["role"] == "assistant" and "tool_calls" in last:
                last["tool_calls"].append(call)
            else:
                messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        elif kind == "custom_tool_call":
            call = {
                "id": item["call_id"],
                "type": "function",
                "function": {
                    "name": item["name"],
                    "arguments": json.dumps({"input": item.get("input") or ""}),
                },
            }
            last = messages[-1] if messages else None
            if last is not None and last["role"] == "assistant" and "tool_calls" in last:
                last["tool_calls"].append(call)
            else:
                messages.append({"role": "assistant", "content": None, "tool_calls": [call]})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            output = item.get("output")
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item["call_id"],
                    "content": output if isinstance(output, str) else _text_of(output),
                }
            )
        # Reasoning and other item types carry nothing a chat upstream can take.
    tools: list[dict[str, Any]] = []
    names: dict[str, tuple[str | None, str]] = {}
    dropped: list[str] = []

    def add(function: Mapping[str, Any], namespace: str | None) -> None:
        chat_name = f"{namespace}__{function['name']}" if namespace else str(function["name"])
        names[chat_name] = (namespace, str(function["name"]))
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": chat_name,
                    "description": function.get("description") or "",
                    "parameters": function.get("parameters") or {"type": "object"},
                },
            }
        )

    for tool in body.get("tools") or ():
        if tool.get("type") == "function":
            add(tool, None)
        elif tool.get("type") == "custom":
            fmt = tool.get("format")
            syntax = fmt.get("syntax") if isinstance(fmt, Mapping) else None
            described = str(tool.get("description") or "")
            if syntax:
                described += f"\n(Freeform tool: put the raw {syntax} input in `input`.)"
            names[str(tool["name"])] = (FREEFORM, str(tool["name"]))
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": str(tool["name"]),
                        "description": described,
                        "parameters": {
                            "type": "object",
                            "properties": {"input": {"type": "string"}},
                            "required": ["input"],
                        },
                    },
                }
            )
        elif tool.get("type") == "namespace":
            for inner in tool.get("tools") or ():
                if inner.get("type", "function") == "function":
                    add(inner, str(tool["name"]))
        elif str(tool.get("type")) not in dropped:
            dropped.append(str(tool.get("type")))
    chat: dict[str, Any] = {"model": body.get("model"), "messages": messages}
    if tools:
        chat["tools"] = tools
    if isinstance(body.get("tool_choice"), str):
        chat["tool_choice"] = body["tool_choice"]
    if isinstance(body.get("parallel_tool_calls"), bool):
        chat["parallel_tool_calls"] = body["parallel_tool_calls"]
    if isinstance(body.get("max_output_tokens"), int):
        chat["max_tokens"] = body["max_output_tokens"]
    return chat, names, dropped


def _first_message(completion: Mapping[str, Any]) -> Mapping[str, Any]:
    choices = completion.get("choices") or [{}]
    message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
    return message if isinstance(message, Mapping) else {}


def _sse(obj: Mapping[str, Any]) -> str:
    return f"event: {obj['type']}\ndata: {json.dumps(obj)}\n\n"


def chat_to_responses_sse(
    completion: Mapping[str, Any], names: Mapping[str, tuple[str | None, str]]
) -> Iterator[str]:
    """A chat completion as Responses API server-sent events."""
    rid = "resp_" + uuid.uuid4().hex[:24]
    yield _sse({"type": "response.created", "response": {"id": rid, "status": "in_progress"}})
    message = _first_message(completion)
    if message.get("content"):
        item = {
            "type": "message",
            "role": "assistant",
            "id": "msg_" + uuid.uuid4().hex[:16],
            "status": "completed",
            "content": [{"type": "output_text", "text": message["content"], "annotations": []}],
        }
        yield _sse({"type": "response.output_item.done", "output_index": 0, "item": item})
    for index, call in enumerate(message.get("tool_calls") or (), start=1):
        chat_name = call["function"]["name"]
        namespace, inner = names.get(chat_name, (None, chat_name))
        arguments = call["function"].get("arguments") or "{}"
        if namespace == FREEFORM:
            try:
                parsed = json.loads(arguments)
            except ValueError:
                parsed = None
            raw = parsed.get("input") if isinstance(parsed, Mapping) else None
            item = {
                "type": "custom_tool_call",
                "id": "ctc_" + uuid.uuid4().hex[:16],
                "call_id": call["id"],
                "name": inner,
                "input": raw if isinstance(raw, str) else arguments,
                "status": "completed",
            }
            yield _sse({"type": "response.output_item.done", "output_index": index, "item": item})
            continue
        item = {
            "type": "function_call",
            "id": "fc_" + uuid.uuid4().hex[:16],
            "call_id": call["id"],
            "name": inner,
            "arguments": arguments,
            "status": "completed",
        }
        if namespace:
            item["namespace"] = namespace
        yield _sse({"type": "response.output_item.done", "output_index": index, "item": item})
    usage = completion.get("usage") or {}
    tokens_in = int(usage.get("prompt_tokens") or 0)
    tokens_out = int(usage.get("completion_tokens") or 0)
    yield _sse(
        {
            "type": "response.completed",
            "response": {
                "id": rid,
                "status": "completed",
                "usage": {
                    "input_tokens": tokens_in,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens": tokens_out,
                    "output_tokens_details": {"reasoning_tokens": 0},
                    "total_tokens": tokens_in + tokens_out,
                },
            },
        }
    )


def chat_to_chat_sse(completion: Mapping[str, Any], include_usage: bool) -> Iterator[str]:
    """A chat completion as chat-completion-chunk server-sent events."""
    choices = completion.get("choices") or [{}]
    message = _first_message(completion)
    base = {
        "id": completion.get("id") or "chatcmpl-shim",
        "object": "chat.completion.chunk",
        "created": completion.get("created") or int(time.time()),
        "model": completion.get("model"),
    }
    delta: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
    if message.get("tool_calls"):
        delta["tool_calls"] = [
            {
                "index": i,
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["function"]["name"],
                    "arguments": call["function"].get("arguments") or "",
                },
            }
            for i, call in enumerate(message["tool_calls"])
        ]
    finish = choices[0].get("finish_reason") if isinstance(choices[0], Mapping) else None
    first = {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
    yield f"data: {json.dumps(first)}\n\n"
    final: dict[str, Any] = {
        **base,
        "choices": [{"index": 0, "delta": {}, "finish_reason": finish or "stop"}],
    }
    yield f"data: {json.dumps(final)}\n\n"
    if include_usage and completion.get("usage"):
        yield f"data: {json.dumps({**base, 'choices': [], 'usage': completion['usage']})}\n\n"
    yield "data: [DONE]\n\n"


#: A Gemini API model call; an optional ``/v1`` prefix lets a harness use :attr:`WireShim.url`
#: as its base URL.
GEMINI_PATH = re.compile(
    r"^(?:/v1)?/v1(?:beta|alpha)?/models/([^/:]+):(generateContent|streamGenerateContent)$"
)


def _gemini_text(content: object) -> str:
    parts = content.get("parts") if isinstance(content, Mapping) else None
    texts = [
        p["text"]
        for p in parts or ()
        if isinstance(p, Mapping) and isinstance(p.get("text"), str) and not p.get("thought")
    ]
    return "\n".join(texts)


def _gemini_result(response: object) -> str:
    if isinstance(response, Mapping):
        for key in ("output", "error"):
            if isinstance(response.get(key), str):
                return str(response[key])
    return json.dumps(response, default=str)


def gemini_to_chat(body: Mapping[str, Any], model: str) -> dict[str, Any]:
    """A Gemini API ``generateContent`` request as one chat-completions request.

    Text parts become message content (thoughts are dropped), ``functionCall`` parts
    become tool calls and ``functionResponse`` parts tool messages, both keyed by the
    part's ``id``; ``functionDeclarations`` become function tools."""
    messages: list[dict[str, Any]] = []
    system = _gemini_text(body.get("systemInstruction"))
    if system:
        messages.append({"role": "system", "content": system})
    for content in body.get("contents") or ():
        if not isinstance(content, Mapping):
            raise ValueError("a Gemini content entry must be an object")
        parts = [p for p in content.get("parts") or () if isinstance(p, Mapping)]
        text = _gemini_text(content)
        if content.get("role") == "model":
            calls = [p["functionCall"] for p in parts if isinstance(p.get("functionCall"), Mapping)]
            message: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                message["tool_calls"] = [
                    {
                        "id": str(call.get("id") or f"call_{len(messages)}_{i}"),
                        "type": "function",
                        "function": {
                            "name": str(call.get("name")),
                            "arguments": json.dumps(call.get("args") or {}),
                        },
                    }
                    for i, call in enumerate(calls)
                ]
            messages.append(message)
            continue
        for part in parts:
            result = part.get("functionResponse")
            if isinstance(result, Mapping):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(result.get("id") or result.get("name")),
                        "content": _gemini_result(result.get("response")),
                    }
                )
        if text:
            messages.append({"role": "user", "content": text})
    tools = [
        {
            "type": "function",
            "function": {
                "name": str(declaration.get("name")),
                "description": str(declaration.get("description") or ""),
                "parameters": declaration.get("parametersJsonSchema")
                or declaration.get("parameters")
                or {"type": "object", "properties": {}},
            },
        }
        for tool in body.get("tools") or ()
        if isinstance(tool, Mapping)
        for declaration in tool.get("functionDeclarations") or ()
        if isinstance(declaration, Mapping)
    ]
    chat: dict[str, Any] = {"model": model, "messages": messages}
    if tools:
        chat["tools"] = tools
    return chat


def chat_to_gemini(completion: Mapping[str, Any]) -> dict[str, Any]:
    """A chat completion as a Gemini API ``GenerateContentResponse``."""
    message = _first_message(completion)
    parts: list[dict[str, Any]] = []
    if isinstance(message.get("content"), str) and message["content"]:
        parts.append({"text": message["content"]})
    for call in message.get("tool_calls") or ():
        function = call["function"]
        arguments = json.loads(function.get("arguments") or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("tool call arguments must be a JSON object")
        parts.append(
            {"functionCall": {"id": call["id"], "name": function["name"], "args": arguments}}
        )
    usage = completion.get("usage")
    if not isinstance(usage, Mapping):
        usage = {}
    return {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts or [{"text": ""}]},
                "finishReason": "STOP",
                "index": 0,
            }
        ],
        "usageMetadata": {
            "promptTokenCount": int(usage.get("prompt_tokens") or 0),
            "candidatesTokenCount": int(usage.get("completion_tokens") or 0),
            "totalTokenCount": int(usage.get("total_tokens") or 0),
        },
        "modelVersion": str(completion.get("model") or ""),
    }


class WireShim:
    """Serves the shim on ``host:port`` (``port=0`` picks a free one)."""

    def __init__(
        self,
        upstream: Upstream,
        *,
        chain: Sequence[str] = (),
        fallback: bool = False,
        models: Sequence[str] = (),
        transcript_path: Path | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.upstream = upstream
        self.chain = tuple(chain)
        self.fallback = fallback
        self.models = tuple(models) or self.chain
        self.transcript_path = transcript_path
        self.dropped_tools: list[str] = []
        self._lock = threading.Lock()
        self._http = _ShimServer((host, port), _ShimHandler)
        self._http.shim = self
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._http.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def start(self) -> str:
        self._thread.start()
        return self.url

    def stop(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    def __enter__(self) -> WireShim:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def _call(self, body: dict[str, Any], model: object) -> tuple[int, dict[str, Any]]:
        request = {**body, "model": model}
        try:
            status, reply = self.upstream(request)
        except Exception as error:  # noqa: BLE001 -- an upstream fault is a 502, not a crash
            status = 502
            reply = error_body(f"upstream error: {type(error).__name__}", "upstream", 502)
        if self.transcript_path is not None:
            message = _first_message(reply) if 200 <= status < 300 else None
            line = json.dumps(
                {
                    "model": model,
                    "status": status,
                    "messages": body.get("messages"),
                    "reply": message,
                },
                ensure_ascii=False,
                default=str,
            )
            with self._lock, self.transcript_path.open("a", encoding="utf-8") as out:
                out.write(line + "\n")
        return status, reply

    def complete(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Forward one logical chat request; ``(status, completion or error body)``."""
        model = body.get("model")
        request = {k: v for k, v in body.items() if k not in _CHAT_DROP}
        if self.chain and model not in self.chain:
            return 400, error_body(
                f"model {model!r} is not in the declared chain {list(self.chain)}",
                "invalid_request_error",
                "undeclared_model",
            )
        status, reply = self._call(request, model)
        if self.fallback and self.chain and status in RETRIABLE:
            for following in self.chain[self.chain.index(str(model)) + 1 :]:
                status, reply = self._call(request, following)
                if status not in RETRIABLE:
                    break
        return status, reply


class _ShimServer(ThreadingHTTPServer):
    daemon_threads = True
    shim: WireShim


class _ShimHandler(BaseHTTPRequestHandler):
    server: _ShimServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- stdlib signature
        return

    def _json(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, events: Iterable[str]) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "close")
        self.end_headers()
        for event in events:
            self.wfile.write(event.encode())
            self.wfile.flush()
        self.close_connection = True

    def _body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("content-length") or "0")
            if not 0 <= length <= _MAX_BODY_BYTES:
                return None
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        if self.path.rstrip("/") == "/v1/models":
            models = self.server.shim.models
            data = [{"id": m, "object": "model", "owned_by": "shim"} for m in models]
            self._json(200, {"object": "list", "data": data})
        else:
            self._json(404, error_body("not found", "not_found", 404))

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        shim = self.server.shim
        path = self.path.split("?", 1)[0].rstrip("/")
        body = self._body()
        if body is None:
            message = "request body must be a JSON object"
            self._json(400, error_body(message, "invalid_request", 400))
            return
        if path == "/v1/chat/completions":
            offered = offered_tools(body)
            stream = bool(body.get("stream"))
            options = body.get("stream_options")
            include_usage = isinstance(options, Mapping) and bool(options.get("include_usage"))
            status, completion = shim.complete(body)
            if status >= 400:
                self._json(status, completion)
                return
            try:
                completion = remap_completion(completion, offered)
                events = list(chat_to_chat_sse(completion, include_usage)) if stream else None
            except Exception:  # noqa: BLE001 -- a malformed upstream reply is a 502, not a crash
                self._json(502, error_body(MALFORMED, "bad_upstream", 502))
                return
            if events is None:
                self._json(status, completion)
            else:
                self._stream(events)
        elif path == "/v1/responses":
            chat, names, dropped = responses_to_chat(body)
            for kind in dropped:
                if kind not in shim.dropped_tools:
                    shim.dropped_tools.append(kind)
            status, completion = shim.complete(chat)
            if status >= 400:
                self._json(status, completion)
                return
            try:
                completion = remap_completion(completion, list(names))
                events = list(chat_to_responses_sse(completion, names))
            except Exception:  # noqa: BLE001 -- a malformed upstream reply is a 502, not a crash
                self._json(502, error_body(MALFORMED, "bad_upstream", 502))
                return
            self._stream(events)
        elif gemini := GEMINI_PATH.match(path):
            try:
                chat = gemini_to_chat(body, gemini.group(1))
            except Exception:  # noqa: BLE001 -- an unreadable request is a 400, not a crash
                self._json(400, error_body("unreadable Gemini request", "invalid_request", 400))
                return
            status, completion = shim.complete(chat)
            if status >= 400:
                self._json(status, completion)
                return
            try:
                reply = chat_to_gemini(remap_completion(completion, offered_tools(chat)))
            except Exception:  # noqa: BLE001 -- a malformed upstream reply is a 502, not a crash
                self._json(502, error_body(MALFORMED, "bad_upstream", 502))
                return
            if gemini.group(2) == "streamGenerateContent":
                self._stream([f"data: {json.dumps(reply)}\r\n\r\n"])
            else:
                self._json(status, reply)
        else:
            self._json(404, error_body("not found", "not_found", 404))


__all__ = [
    "FREEFORM",
    "GEMINI_PATH",
    "MALFORMED",
    "RETRIABLE",
    "Upstream",
    "WireShim",
    "chat_to_chat_sse",
    "chat_to_gemini",
    "chat_to_responses_sse",
    "error_body",
    "gemini_to_chat",
    "http_upstream",
    "offered_tools",
    "remap_completion",
    "remap_tool_calls",
    "responses_to_chat",
]
