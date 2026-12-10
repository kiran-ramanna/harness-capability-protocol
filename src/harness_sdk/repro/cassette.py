"""Cassettes: record an OpenAI-compatible model's replies, then serve them back.

:class:`Recorder` wraps any shim upstream (:data:`~harness_sdk.adapters.shim.Upstream`)
and appends one JSON line per model call to a cassette: the requested model, the
request's tools and parameters, a digest of its messages, the status, the response and
its token usage. Put it behind :class:`~harness_sdk.adapters.shim.WireShim` and point a
harness at the shim to record a run::

    upstream = Recorder(http_upstream(base_url, api_key), Path("run.cassette.jsonl"))
    with WireShim(upstream) as shim:
        ...  # the harness talks to shim.url

:class:`Replay` is an upstream that answers from a cassette: a request gets the next
unserved recorded response with the same request key (a digest of everything the
upstream sees), so a run against the same cassette gets the same replies in the same
order without a model. A request the cassette does not hold is answered with 404
(``cassette_miss``) and counted in :attr:`Replay.misses`.

Secrets never reach a cassette. The shim passes only the JSON body upstream, so HTTP
headers (``Authorization``, ``api-key``) are never seen; the API key of
:func:`~harness_sdk.adapters.shim.http_upstream` lives in its closure and is never in a
body. Anything secret-looking that is in a body anyway (a key named like
``api_key`` or ``authorization``, a ``Bearer`` token, an ``sk-`` key) is replaced by
``[redacted]`` before it is hashed or written. Messages are written only when the
recorder is created with ``keep_messages=True``; by default a cassette holds their
digest and count.

Each entry the recorder writes also carries two timing fields: ``started_at``, the UTC
time the call was forwarded (RFC 3339 with milliseconds, ``Z`` suffix), and
``elapsed_ms``, the upstream round trip the recorder measured (a float, monotonic clock).
They let a run separate model time from harness and binding time. Both are optional:
replay matches on the request key alone, and neither field is part of the request key
or the messages digest, so cassettes without them stay valid. Standard library only.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness_sdk.adapters.shim import Upstream, error_body

CASSETTE_FORMAT = "hcp-cassette/1"
REDACTED = "[redacted]"
#: Body keys (compared in lower case, ``-`` read as ``_``) whose values are never written.
SECRET_KEYS = frozenset(
    {
        "authorization",
        "proxy_authorization",
        "api_key",
        "apikey",
        "x_api_key",
        "api_token",
        "access_token",
        "refresh_token",
        "id_token",
        "token",
        "secret",
        "client_secret",
        "password",
        "cookie",
        "set_cookie",
    }
)
_SECRET_TEXT = re.compile(r"(?i)\bbearer\s+[^\s\"']+|\bsk-[A-Za-z0-9_-]{8,}")
#: Request fields that are transport, not content: not part of a request key.
TRANSPORT_FIELDS = frozenset({"stream", "stream_options"})


def _secret_key(key: str) -> bool:
    normal = key.lower().replace("-", "_")
    return normal in SECRET_KEYS or normal.endswith(("_api_key", "_secret", "_password"))


def redact(value: Any) -> Any:
    """A copy of ``value`` with secret-named keys and secret-looking strings replaced."""
    if isinstance(value, Mapping):
        return {str(k): REDACTED if _secret_key(str(k)) else redact(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_TEXT.sub(REDACTED, value)
    return value


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def request_key(body: Mapping[str, Any]) -> str:
    """The SHA-256 of the redacted request, without its transport fields."""
    content = {k: v for k, v in body.items() if k not in TRANSPORT_FIELDS}
    return hashlib.sha256(canonical(redact(content))).hexdigest()


def _usage(reply: object) -> Any:
    return reply.get("usage") if isinstance(reply, Mapping) else None


def utc_timestamp(moment: datetime) -> str:
    """``moment`` as UTC RFC 3339 with milliseconds, e.g. ``2026-01-02T03:04:05.678Z``."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def entry_for(
    index: int,
    body: Mapping[str, Any],
    status: int,
    reply: Mapping[str, Any],
    *,
    keep_messages: bool = False,
    started_at: str | None = None,
    elapsed_ms: float | None = None,
) -> dict[str, Any]:
    """The cassette line for one call (already redacted).

    ``started_at`` and ``elapsed_ms`` are written only when given."""
    clean = redact({k: v for k, v in body.items() if k not in TRANSPORT_FIELDS})
    messages = clean.pop("messages", None)
    tools = clean.pop("tools", None)
    model = clean.pop("model", None)
    entry: dict[str, Any] = {
        "index": index,
        "key": request_key(body),
        "model": model,
        "params": clean,
        "tools": tools,
        "message_count": len(messages) if isinstance(messages, list) else None,
        "messages_sha256": hashlib.sha256(canonical(messages)).hexdigest(),
    }
    if keep_messages:
        entry["messages"] = messages
    response = redact(reply)
    entry.update(status=status, response=response, usage=_usage(response))
    if started_at is not None:
        entry["started_at"] = started_at
    if elapsed_ms is not None:
        entry["elapsed_ms"] = float(elapsed_ms)
    return entry


class Recorder:
    """An upstream that forwards to ``upstream`` and appends each call to ``path``.

    ``path`` must be new or empty: a cassette holds exactly one run. ``now`` and
    ``clock`` (wall time and a monotonic clock in seconds) exist for tests."""

    def __init__(
        self,
        upstream: Upstream,
        path: Path,
        *,
        keep_messages: bool = False,
        now: Callable[[], datetime] | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if path.exists() and path.stat().st_size > 0:
            raise ValueError(f"cassette {path} is not empty; use a fresh path per run")
        path.parent.mkdir(parents=True, exist_ok=True)
        header = {"format": CASSETTE_FORMAT, "keep_messages": keep_messages}
        path.write_text(json.dumps(header) + "\n", encoding="utf-8")
        self.upstream = upstream
        self.path = path
        self.keep_messages = keep_messages
        self.calls = 0
        self._now = now or (lambda: datetime.now(UTC))
        self._clock = clock
        self._lock = threading.Lock()

    def __call__(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        started_at = utc_timestamp(self._now())
        start = self._clock()
        status, reply = self.upstream(body)
        elapsed_ms = round((self._clock() - start) * 1000.0, 3)
        with self._lock:
            entry = entry_for(
                self.calls,
                body,
                status,
                reply,
                keep_messages=self.keep_messages,
                started_at=started_at,
                elapsed_ms=elapsed_ms,
            )
            self.calls += 1
            with self.path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        return status, reply


def read_cassette(path: Path) -> list[dict[str, Any]]:
    """The entries of a cassette, in recorded order; raises ``ValueError`` when malformed."""
    lines = path.read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0]) if lines else None
    if not isinstance(header, dict) or header.get("format") != CASSETTE_FORMAT:
        raise ValueError(f"{path} is not a {CASSETTE_FORMAT} cassette")
    entries = []
    for number, line in enumerate(lines[1:], start=2):
        entry = json.loads(line)
        if not isinstance(entry, dict) or not {"key", "status", "response"} <= set(entry):
            raise ValueError(f"{path}:{number}: not a cassette entry")
        entries.append(entry)
    return entries


class Replay:
    """An upstream that serves a cassette back (see the module docstring)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._queues: dict[str, deque[dict[str, Any]]] = {}
        self.total = 0
        for entry in read_cassette(path):
            self._queues.setdefault(str(entry["key"]), deque()).append(entry)
            self.total += 1
        self.served = 0
        self.misses: list[str] = []
        self._lock = threading.Lock()

    @property
    def remaining(self) -> int:
        return self.total - self.served

    def __call__(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        key = request_key(body)
        with self._lock:
            queue = self._queues.get(key)
            if not queue:
                self.misses.append(key)
                message = f"the cassette has no unserved response for request {key[:12]}"
                return 404, error_body(message, "cassette_miss", 404)
            entry = queue.popleft()
            self.served += 1
        return int(entry["status"]), copy.deepcopy(entry["response"])


__all__ = [
    "CASSETTE_FORMAT",
    "REDACTED",
    "SECRET_KEYS",
    "Recorder",
    "Replay",
    "canonical",
    "entry_for",
    "read_cassette",
    "redact",
    "request_key",
    "utc_timestamp",
]
