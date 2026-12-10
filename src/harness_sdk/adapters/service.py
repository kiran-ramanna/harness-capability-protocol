"""The decision service: a harness's tool hooks, decided by a :class:`Binding`.

Each adapter hook posts ``{"harness", "event", "payload"}`` to ``POST /v1/hook`` and acts
on the reply. :class:`DecisionService` maps the payload (:mod:`.events`), delivers
``before_tool`` or ``after_tool`` to the binding, and answers:

* ``{"decision": "allow", "arguments": {...}, "rewritten": bool}`` before a call: run it
  with exactly these arguments;
* ``{"decision": "allow", "content": "...", "rewritten": bool}`` after a call: the result
  the model may see. ``rewritten`` is true when it differs from what the harness reported
  (a guard replaced it, or the result limit cut it); the hook must then hand the model
  ``content`` instead of the harness's own result, or withhold the result;
* ``{"decision": "deny", "reason": "..."}`` otherwise. ``reason`` is the binding's public
  message; a deny carries no arguments and no content ([P-1], [D-6]). A host may pass
  ``refusal``: for a call the binding refuses before it runs, the text it returns (built
  from the provider's own record of the refusal, say ``ToolGrants.denial``) replaces the
  generic message, so the binding's harness and a native hook can show the model the same
  words. It must carry no argument value ([D-6]).

A harness's model-request hook (:data:`~.events.MODEL_HOOK_EVENTS`, Hermes's
``pre_llm_call``) is delivered as ``before_model`` with the new user input as the artifact,
and answered ``{"decision": "allow", "rewritten": bool}`` or a deny. On Hermes that hook can
neither block nor replace the request, so the delivery is observe-only: the binding and its
providers see each user turn, and the decision is recorded, not enforced.

Everything that is not a clean allow is a deny: an unknown harness or hook, a payload
without a call id, a binding error, a decision past its deadline. A rewrite of the
arguments is a full replacement ([D-2]); on a harness that merges what a hook returns
into the original arguments (:data:`MERGING_HARNESSES`), a rewrite that drops an original
key, or is empty, cannot be expressed and is denied. ``after_tool`` is delivered once per
call that was allowed and ran; a repeat gets the first answer, and a report for a call
the service never allowed is answered with a deny and not delivered.

Calls are keyed by the harness's call id, with no session scope: ids must be unique for
the life of one service, and a reused id is denied.

:class:`DecisionServer` serves the service over stdlib HTTP, on loopback unless
``allow_remote`` is set, with the binding on its own event-loop thread. With a ``token``
every request must carry ``Authorization: Bearer <token>`` (hooks send
``$HCP_DECIDE_TOKEN``). ``GET /healthz`` reports whether the session is open and which
calls are still in flight; ``GET /v1/log`` returns the decision log.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, cast

from harness_sdk.adapters.events import (
    CallStatus,
    EventError,
    ModelInputEvent,
    Phase,
    ToolEvent,
    is_model_hook,
    map_event,
    map_model_input,
)
from harness_sdk.binding import (
    GENERIC_DENY_MESSAGE,
    AfterTool,
    BeforeModel,
    BeforeTool,
    Binding,
    DecisionKind,
    Outcome,
    SessionStart,
)
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.substitution.control_safety import ContentArtifact

#: Largest request body the server reads; a larger one is refused.
MAX_BODY_BYTES = 4 * 1024 * 1024

#: Harnesses whose hooks merge returned arguments into the originals instead of replacing them.
MERGING_HARNESSES = frozenset({"openclaw", "hermes", "gemini", "crush"})

#: Environment variable the shipped hooks read the per-run bearer token from.
TOKEN_ENV = "HCP_DECIDE_TOKEN"

_TERMINAL: Mapping[CallStatus, tuple[te.ToolExecutionTerminalDisposition, te.ToolFailureKind]] = {
    CallStatus.FAILED: (te.ToolExecutionTerminalDisposition.FAILED, te.ToolFailureKind.TOOL),
    CallStatus.CANCELLED: (
        te.ToolExecutionTerminalDisposition.CANCELLED,
        te.ToolFailureKind.CANCELLED,
    ),
    CallStatus.TIMED_OUT: (
        te.ToolExecutionTerminalDisposition.TIMED_OUT,
        te.ToolFailureKind.TIMEOUT,
    ),
}


def deny(reason: str = GENERIC_DENY_MESSAGE) -> dict[str, object]:
    """The one deny reply shape."""
    return {"decision": "deny", "reason": reason}


@dataclass
class _Call:
    declaration: te.ToolDeclaration
    validated: te.ValidatedToolCall
    after: asyncio.Future[dict[str, object]] | None = None


@dataclass
class DecisionLog:
    """The service's record of every hook it answered, optionally mirrored to JSONL."""

    path: Path | None = None
    records: list[dict[str, object]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def append(self, record: dict[str, object]) -> None:
        line = json.dumps(record, sort_keys=True, default=str)
        with self._lock:
            self.records.append(record)
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as out:
                    out.write(line + "\n")

    def snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self.records)


class ToolFindings(Protocol):
    """A ``tool_ecosystem`` provider that keeps the rule behind each refusal by call id,
    such as :class:`~harness_sdk.adapters.guard.CommandGuardTools` or
    :class:`~harness_sdk.reference.ToolGrants`; the service logs it beside the decision."""

    @property
    def findings(self) -> Mapping[str, str]: ...


#: Builds the text a refused call's model sees from the harness tool name and call id;
#: ``None`` (or an error) keeps the binding's public message.
Refusal = Callable[[str, str], str | None]


class DecisionService:
    """Delivers one harness session's tool hooks to a binding and answers each one."""

    def __init__(
        self,
        binding: Binding,
        harness: HarnessReference,
        identity: ExecutionIdentity,
        *,
        adapter_version: str,
        tools: ToolFindings | None = None,
        log_path: Path | None = None,
        decision_timeout_s: float = 10.0,
        result_limit: te.ToolResultLimit | None = None,
        refusal: Refusal | None = None,
    ) -> None:
        self.binding = binding
        self.harness = harness
        self.identity = identity
        self.adapter_version = adapter_version
        self.tools = tools
        self.log = DecisionLog(log_path)
        self.decision_timeout_s = decision_timeout_s
        self.result_limit = result_limit or te.ToolResultLimit(
            max_inline_chars=100_000, preview_chars=1_000, offload_allowed=False
        )
        self.refusal = refusal
        self._calls: dict[str, _Call] = {}
        self._declarations: dict[str, te.ToolDeclaration] = {}

    @property
    def in_flight(self) -> tuple[str, ...]:
        """Calls allowed to run whose ``after_tool`` has not been delivered.

        Read it on the service's event loop; :meth:`health` does that for other threads.
        """
        return tuple(k for k, c in list(self._calls.items()) if c.after is None)

    async def health(self) -> dict[str, object]:
        """A consistent snapshot of the session state, taken on the service's loop."""
        return {
            "ok": True,
            "harness": self.harness.name,
            "open": self.binding.is_open,
            "in_flight": list(self.in_flight),
            "indeterminate": list(self.binding.indeterminate),
        }

    async def start(self) -> Outcome:
        outcome = await self.binding.session_start(
            SessionStart(harness=self.harness, adapter_version=self.adapter_version)
        )
        self.log.append(
            {"ts": time.time(), "point": "session_start", "decision": outcome.delivered.kind}
        )
        return outcome

    async def close(self) -> None:
        await self.binding.close()

    async def handle(self, body: object) -> dict[str, object]:
        """Answer one hook request. Never raises; every failure is a deny."""
        record: dict[str, object] = {"ts": time.time()}
        try:
            reply = await asyncio.wait_for(self._handle(body, record), self.decision_timeout_s)
        except TimeoutError:
            record["error"] = "decision_timeout"
            reply = deny()
        except EventError as error:
            record["error"] = f"bad_event: {error}"
            reply = deny()
        except Exception as error:  # noqa: BLE001 -- fail closed on anything
            record["error"] = f"service_error: {type(error).__name__}"
            reply = deny()
        record["decision"] = reply["decision"]
        self.log.append(record)
        return reply

    async def _handle(self, body: object, record: dict[str, object]) -> dict[str, object]:
        if not isinstance(body, Mapping):
            raise EventError("request must be a JSON object")
        harness, hook = body.get("harness"), body.get("event")
        record.update(harness=harness, event=hook)
        if harness != self.harness.name:
            raise EventError(f"this service serves {self.harness.name!r}, not {harness!r}")
        if not isinstance(hook, str):
            raise EventError("event must be a string")
        if is_model_hook(harness, hook):
            return await self._model_input(
                map_model_input(harness, hook, body.get("payload")), record
            )
        event = map_event(harness, hook, body.get("payload"))
        record.update(phase=event.phase.value, tool=event.tool_name, call_id=event.call_id)
        if event.phase is Phase.BEFORE:
            record["arguments_sha256"] = hashlib.sha256(
                json.dumps(event.arguments, sort_keys=True, default=str).encode()
            ).hexdigest()
            return await self._before(event, record)
        record["status"] = event.status.value
        return await self._after(event, record)

    def _declaration(self, tool_name: str) -> te.ToolDeclaration:
        declaration = self._declarations.get(tool_name)
        if declaration is None:
            harness = self.harness.name
            declaration = te.ToolDeclaration(
                tool_id=f"{harness}.{tool_name}",
                name=tool_name,
                description=f"{harness} native tool {tool_name}",
                input_schema={"type": "object"},
                route=te.ToolRoute(kind=te.ToolSourceKind.LOCAL, binding_id=f"{harness}:native"),
                execution_mode=te.ToolExecutionMode.SEQUENTIAL,
                availability=te.ToolAvailability.ACTIVE,
                # Undeclared native tools are treated as side-effecting, so they are journaled.
                effects=te.ToolEffectHints(
                    read_only=False, destructive=False, open_world=True, mutable=True
                ),
            )
            self._declarations[tool_name] = declaration
        return declaration

    async def _before(self, event: ToolEvent, record: dict[str, object]) -> dict[str, object]:
        declaration = self._declaration(event.tool_name)
        call = te.ToolCall(
            invocation_id=event.call_id,
            tool_id=declaration.tool_id,
            tool_name=declaration.name,
            arguments=cast("te.JsonObject", dict(event.arguments)),
            scope=te.ToolScope(identity=self.identity),
            catalog_revision=f"{self.harness.name}-native",
        )
        outcome = await self.binding.before_tool(
            BeforeTool(
                declaration=declaration,
                call=call,
                context=te.ToolPolicyContext(
                    interactive=False, autonomous=True, channel=f"adapter:{self.harness.name}"
                ),
            )
        )
        self._note(outcome, record)
        if self.tools is not None and event.call_id in self.tools.findings:
            record["rule"] = self.tools.findings[event.call_id]
        if not outcome.proceeds or outcome.arguments is None:
            return deny(
                self._refusal_text(event, record)
                or outcome.delivered.public_message
                or GENERIC_DENY_MESSAGE
            )
        arguments = dict(outcome.arguments)
        rewritten = outcome.delivered.kind is DecisionKind.REWRITE
        if (
            rewritten
            and self.harness.name in MERGING_HARNESSES
            and (not arguments or not set(event.arguments) <= set(arguments))
        ):
            # The harness would merge this into the original arguments, so the call would
            # not run with exactly what was decided ([D-2]).
            await self.binding.journal_tool_outcome(event.call_id, "blocked")
            record["error"] = "rewrite_not_expressible"
            return deny()
        validated = te.ValidatedToolCall(
            call=call, normalized_arguments=cast("te.JsonObject", arguments), adjustments=()
        )
        self._calls[event.call_id] = _Call(declaration, validated)
        return {
            "decision": "allow",
            "arguments": arguments,
            "rewritten": rewritten,
        }

    def _refusal_text(self, event: ToolEvent, record: dict[str, object]) -> str | None:
        """The host's text for this refusal, or ``None`` to keep the binding's message."""
        if self.refusal is None:
            return None
        try:
            text = self.refusal(event.tool_name, event.call_id)
        except Exception as error:  # noqa: BLE001 -- keep the binding's message
            record["refusal_error"] = type(error).__name__
            return None
        if not isinstance(text, str) or not text:
            return None
        record["refusal"] = "host"
        return text

    async def _model_input(
        self, event: ModelInputEvent, record: dict[str, object]
    ) -> dict[str, object]:
        record.update(phase="model_input", artifact_id=event.artifact_id)
        record["text_sha256"] = hashlib.sha256(event.text.encode()).hexdigest()
        outcome = await self.binding.before_model(
            BeforeModel(artifact=ContentArtifact(artifact_id=event.artifact_id, text=event.text))
        )
        self._note(outcome, record)
        if not outcome.proceeds:
            return deny(outcome.delivered.public_message or GENERIC_DENY_MESSAGE)
        return {
            "decision": "allow",
            "rewritten": outcome.delivered.kind is DecisionKind.REWRITE,
        }

    async def _after(self, event: ToolEvent, record: dict[str, object]) -> dict[str, object]:
        entry = self._calls.get(event.call_id)
        if entry is None:
            record["delivered"] = False
            return deny()
        if entry.after is not None:
            record["delivered"] = "repeat"
            return dict(await asyncio.shield(entry.after))
        future: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        entry.after = future
        try:
            reply = await self._deliver_after(event, entry, record)
        except BaseException:
            future.set_result(deny())
            raise
        future.set_result(reply)
        return reply

    async def _deliver_after(
        self, event: ToolEvent, entry: _Call, record: dict[str, object]
    ) -> dict[str, object]:
        if not event.ran:
            await self.binding.journal_tool_outcome(event.call_id, "blocked")
            record["delivered"] = "not_run"
            return deny()
        if event.status is CallStatus.COMPLETED:
            terminal = te.ToolExecutionTerminal(
                invocation_id=event.call_id,
                sequence=0,
                disposition=te.ToolExecutionTerminalDisposition.COMPLETED,
                result=te.NativeToolResult(
                    content=(
                        te.NativeToolContent(kind=te.NativeContentKind.TEXT, text=event.output),
                    )
                ),
            )
        else:
            disposition, kind = _TERMINAL[event.status]
            terminal = te.ToolExecutionTerminal(
                invocation_id=event.call_id,
                sequence=0,
                disposition=disposition,
                failure=te.ToolFailure(
                    kind=kind, code=f"tool_{event.status.value}", message=event.output or "-"
                ),
            )
        outcome = await self.binding.after_tool(
            AfterTool(
                declaration=entry.declaration,
                call=entry.validated,
                terminal=terminal,
                limit=self.result_limit,
            )
        )
        self._note(outcome, record)
        record["delivered"] = True
        if not outcome.proceeds:
            return deny(outcome.delivered.public_message or GENERIC_DENY_MESSAGE)
        if outcome.content is None:
            return {"decision": "allow", "content": None, "rewritten": False}
        content = outcome.content.text
        reported = event.output if event.status is CallStatus.COMPLETED else event.output or "-"
        rewritten = content != reported or outcome.delivered.kind is DecisionKind.REWRITE
        record["rewritten"] = rewritten
        return {"decision": "allow", "content": content, "rewritten": rewritten}

    @staticmethod
    def _note(outcome: Outcome, record: dict[str, object]) -> None:
        record.update(
            point=outcome.point.value,
            kind=outcome.delivered.kind.value,
            reason_code=outcome.delivered.reason_code,
            sequence=outcome.sequence,
            recorded=outcome.recorded,
        )


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- stdlib signature
        return

    def _reply(self, status: int, body: object) -> None:
        data = json.dumps(body, default=str).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        token = self.server.owner.token
        if token is None:
            return True
        sent = self.headers.get("authorization") or ""
        if hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
            return True
        self._reply(401, deny())
        return False

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        if not self._authorized():
            return
        owner = self.server.owner
        service = owner.service
        if self.path == "/healthz":
            try:
                self._reply(200, owner.call(service.health()))
            except Exception:  # noqa: BLE001 -- report unhealthy, never crash the handler
                self._reply(503, {"ok": False})
        elif self.path == "/v1/log":
            self._reply(200, service.log.snapshot())
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        if not self._authorized():
            return
        if self.path != "/v1/hook":
            self._reply(404, deny())
            return
        try:
            length = int(self.headers.get("content-length") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._reply(413, deny())
            return
        try:
            body: object = json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            body = None
        owner = self.server.owner
        try:
            reply = owner.call(owner.service.handle(body))
        except Exception:  # noqa: BLE001 -- fail closed
            reply = deny()
        self._reply(200, reply)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    owner: DecisionServer


def is_loopback(host: str) -> bool:
    """Whether ``host`` names only the loopback interface."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class DecisionServer:
    """Serves a :class:`DecisionService` on ``host:port`` (``port=0`` picks a free one).

    The service decides for whoever can reach it, so it binds loopback only; any other
    host needs ``allow_remote=True``. With ``token`` set, every request must carry
    ``Authorization: Bearer <token>``; anything else gets a 401 and a deny.
    """

    def __init__(
        self,
        service: DecisionService,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        token: str | None = None,
        allow_remote: bool = False,
    ) -> None:
        if not allow_remote and not is_loopback(host):
            raise ValueError(f"refusing to serve decisions on non-loopback host {host!r}")
        if token is not None and not token:
            raise ValueError("token must be non-empty")
        self.service = service
        self.token = token
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._http = _Server((host, port), _Handler)
        self._http.owner = self
        self._http_thread = threading.Thread(target=self._http.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._http.server_address[:2]
        return f"http://{host!s}:{port}"

    def call(self, coroutine: Any) -> Any:
        """Run a coroutine on the binding's loop and wait for it."""
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result(self.service.decision_timeout_s + 5)

    def start(self) -> str:
        self._loop_thread.start()
        self.call(self.service.start())
        self._http_thread.start()
        return self.url

    def stop(self) -> None:
        if not self._loop_thread.is_alive():  # never started
            self._http.server_close()
            self._loop.close()
            return
        if self._http_thread.is_alive():
            self._http.shutdown()
        self._http.server_close()
        try:
            self.call(self.service.close())
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop_thread.join(timeout=5)
            if not self._loop_thread.is_alive():
                self._loop.close()

    def __enter__(self) -> DecisionServer:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


__all__ = [
    "MAX_BODY_BYTES",
    "MERGING_HARNESSES",
    "TOKEN_ENV",
    "DecisionLog",
    "DecisionServer",
    "DecisionService",
    "Refusal",
    "deny",
    "is_loopback",
]
