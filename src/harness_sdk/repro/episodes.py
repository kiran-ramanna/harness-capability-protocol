"""Shared pieces of tier-1 targets: episode records checked against their cassettes, a
seeded stratified bootstrap, and fixed number formats.

A recorded run leaves one JSON record per episode next to the episode's cassette
(``hcp-cassette/1``). A tier-1 target rebuilds its tables from the records, after
checking each one against its cassette with :func:`check_episode`. The record fields this
module reads are the *episode record contract* every experiment runner follows:

- ``cassette``: the cassette's path relative to the record's folder;
- ``cassette_sha256``: its SHA-256, written by the runner when the episode ended;
- ``cassette_entries``: the number of entries (model calls) in it;
- ``final_text``: :func:`final_text` of the entries;
- ``tokens``: :func:`token_totals` of the entries;
- ``tool_prefix``: the prefix the harness puts before tool names (may be empty);
- ``denials``: ``[{"call_id", "tool", "reason"}]``, the calls a policy blocked;
- ``executed_calls``: ``[{"tool", "arguments", ...}]``, the calls that ran, in order.

These are checked, not trusted: a denial must name a tool call the model asked for in the
cassette, and the executed calls must be, in order, calls the model asked for and that
were not denied. What a cassette cannot show (the benchmark's own scores, for one) is
taken from the record; the target's notes say which.

:func:`bootstrap` resamples units with replacement within each stratum. Every unit is a
vector of non-negative integers (counts, or values scaled to integers); a resample is the
vector sum over the drawn units, so every statistic is a ratio of sums. The random stream
is ``random.Random(seed)`` with a string seed, which Python hashes with SHA-512, so the
same seed gives the same draws on every run. Standard library only.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from harness_sdk.repro.cassette import read_cassette
from harness_sdk.repro.inputs import InputError, InputSet

TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")


@dataclass(frozen=True, slots=True)
class RequestedCall:
    """A tool call the model asked for: its id, name and arguments (parsed when JSON)."""

    id: str
    name: str
    arguments: Any


@dataclass(frozen=True, slots=True)
class CassetteSummary:
    entries: int
    final_text: str
    tokens: dict[str, int]
    calls: tuple[RequestedCall, ...]


def _ok(entry: Mapping[str, Any]) -> bool:
    return 200 <= int(entry.get("status", 0)) < 300


def final_text(entries: Sequence[Mapping[str, Any]]) -> str:
    """The last successful reply's text when it has no tool calls; else ``""``."""
    for entry in reversed(entries):
        if not _ok(entry):
            continue
        choices = (entry.get("response") or {}).get("choices") or [{}]
        message = choices[0].get("message") or {}
        if message.get("tool_calls"):
            return ""
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return str(content or "")
    return ""


def token_totals(entries: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Summed ``usage`` of the responses, with reasoning tokens when reported."""
    totals: dict[str, int] = {}
    for entry in entries:
        usage = (entry.get("response") or {}).get("usage") or {}
        for key in TOKEN_KEYS:
            if isinstance(usage.get(key), int):
                totals[key] = totals.get(key, 0) + usage[key]
        details = usage.get("completion_tokens_details") or {}
        if isinstance(details.get("reasoning_tokens"), int):
            totals["reasoning_tokens"] = (
                totals.get("reasoning_tokens", 0) + details["reasoning_tokens"]
            )
    return totals


def requested_calls(entries: Sequence[Mapping[str, Any]]) -> tuple[RequestedCall, ...]:
    """Every tool call the model asked for in successful replies, in order."""
    calls = []
    for entry in entries:
        if not _ok(entry):
            continue
        for choice in (entry.get("response") or {}).get("choices") or []:
            for call in (choice.get("message") or {}).get("tool_calls") or []:
                function = call.get("function") or {}
                raw = function.get("arguments")
                try:
                    arguments = json.loads(raw) if isinstance(raw, str) else raw
                except ValueError:
                    arguments = raw
                calls.append(
                    RequestedCall(str(call.get("id")), str(function.get("name")), arguments)
                )
    return tuple(calls)


def summarize_cassette(inputs: InputSet, relative: str) -> CassetteSummary:
    try:
        entries = read_cassette(inputs.path(relative))
    except ValueError as error:
        raise InputError(f"{inputs.name}: {error}") from error
    return CassetteSummary(
        len(entries), final_text(entries), token_totals(entries), requested_calls(entries)
    )


def cassette_of(inputs: InputSet, record_path: str, record: Mapping[str, Any]) -> str:
    """The input-relative path of a record's cassette, checked against the record's
    ``cassette_sha256``; raises :class:`InputError`."""
    name = record.get("cassette")
    if not isinstance(name, str) or not name:
        raise InputError(f"{record_path}: no cassette named")
    relative = (PurePosixPath(record_path).parent / PurePosixPath(name).name).as_posix()
    if relative not in inputs.sha256:
        raise InputError(f"{record_path}: its cassette {relative} is not in the input set")
    if record.get("cassette_sha256") != inputs.sha256[relative]:
        raise InputError(
            f"{record_path}: cassette_sha256 does not match {relative} "
            "(the record and its cassette are not from the same episode)"
        )
    return relative


def check_episode(record: Mapping[str, Any], summary: CassetteSummary) -> list[str]:
    """What in ``record`` disagrees with its cassette (empty when nothing does)."""
    problems = []
    if record.get("cassette_entries") != summary.entries:
        problems.append(
            f"cassette_entries {record.get('cassette_entries')}, cassette has {summary.entries}"
        )
    if record.get("final_text") != summary.final_text:
        problems.append("final_text differs from the cassette's last reply")
    if record.get("tokens") != summary.tokens:
        problems.append(f"tokens {record.get('tokens')}, cassette sums to {summary.tokens}")
    prefix = str(record.get("tool_prefix") or "")
    by_id = {call.id: call for call in summary.calls}
    denied = set()
    for denial in record.get("denials") or []:
        call = by_id.get(str(denial.get("call_id")))
        tool = str(denial.get("tool"))
        if call is None or tool not in (call.name, call.name.removeprefix(prefix)):
            problems.append(f"denial of {tool} ({denial.get('call_id')}) is not a requested call")
        else:
            denied.add(call.id)
    allowed = [call for call in summary.calls if call.id not in denied]
    position = 0
    for number, executed in enumerate(record.get("executed_calls") or []):
        name = prefix + str(executed.get("tool"))
        wanted = (name, executed.get("arguments"))
        while position < len(allowed) and (
            (allowed[position].name, allowed[position].arguments) != wanted
        ):
            position += 1
        if position == len(allowed):
            problems.append(
                f"executed call {number} ({executed.get('tool')}) is not, in order, an allowed "
                "requested call"
            )
            break
        position += 1
    return problems


# --- statistics --------------------------------------------------------------------------


def _pack(vector: Sequence[int], width: int) -> int:
    packed = 0
    for position, value in enumerate(vector):
        if value < 0:
            raise ValueError("bootstrap unit values must be non-negative")
        packed |= value << (position * width)
    return packed


def bootstrap(
    strata: Mapping[str, Sequence[Sequence[int]]], *, resamples: int, seed: str
) -> Iterator[dict[str, tuple[int, ...]]]:
    """Per resample, the field sums of each stratum over units drawn with replacement.

    ``strata`` maps a stratum name to its units, each a vector of non-negative integers of
    one common length. Strata are drawn in sorted order, each keeping its size.
    """
    names = sorted(strata)
    fields = {len(unit) for name in names for unit in strata[name]}
    if len(fields) > 1:
        raise ValueError("bootstrap units must all have the same length")
    size = fields.pop() if fields else 0
    largest = max((v for name in names for unit in strata[name] for v in unit), default=0)
    count = max((len(strata[name]) for name in names), default=0)
    width = max(1, (largest * count).bit_length() + 1)
    mask = (1 << width) - 1
    packed = {name: [_pack(unit, width) for unit in strata[name]] for name in names}
    rng = random.Random(seed)
    for _ in range(resamples):
        sums = {}
        for name in names:
            units = packed[name]
            drawn = rng.choices(range(len(units)), k=len(units)) if units else []
            total = sum(units[i] for i in drawn)
            sums[name] = tuple((total >> (k * width)) & mask for k in range(size))
        yield sums


def percentile(values: Sequence[float], q: float) -> float:
    """The ``q`` quantile of ``values`` by linear interpolation between order statistics."""
    ordered = sorted(values)
    if not ordered:
        raise ValueError("no values")
    h = (len(ordered) - 1) * q
    low = math.floor(h)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (h - low) * (ordered[high] - ordered[low])


def interval(values: Sequence[float], level: float = 0.95) -> tuple[float, float] | None:
    """The percentile interval of the defined resample values, or ``None`` when none is."""
    if not values:
        return None
    tail = (1 - level) / 2
    return percentile(values, tail), percentile(values, 1 - tail)


def _signed(value: float) -> str:
    text = f"{value:+.1f}"
    return "+0.0" if text == "-0.0" else text


def percent(value: float | None) -> str:
    """A share as a percentage with one decimal, or ``n/a``."""
    return "n/a" if value is None else f"{100 * value:.1f}"


def points(value: float | None) -> str:
    """A difference of shares in signed percentage points, or ``n/a``."""
    return "n/a" if value is None else _signed(100 * value)


def percent_interval(bounds: tuple[float, float] | None, *, signed: bool = False) -> str:
    if bounds is None:
        return "n/a"
    show = points if signed else percent
    return f"[{show(bounds[0])}, {show(bounds[1])}]"


def excludes_zero(bounds: tuple[float, float] | None) -> bool:
    return bounds is not None and (bounds[0] > 0 or bounds[1] < 0)


__all__ = [
    "CassetteSummary",
    "RequestedCall",
    "bootstrap",
    "cassette_of",
    "check_episode",
    "excludes_zero",
    "final_text",
    "interval",
    "percent",
    "percent_interval",
    "percentile",
    "points",
    "requested_calls",
    "summarize_cassette",
    "token_totals",
]
