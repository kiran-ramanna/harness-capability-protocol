"""Hash-chained observation records and their verification.

A provider that retains observations may chain them: each :class:`RecordedObservation`
carries the SHA-256 ``digest`` of its own canonical form together with the digest of the
record admitted before it. A reader holding a replayed page can then show that no record
was altered, removed or reordered inside the page; given the digest it last trusted
(``anchor``), that the page continues from it; and given a head digest published
independently of the page (``expected_head``), that nothing was cut from the page's end.

The chain proves integrity, not authenticity. Anyone able to rewrite the whole store can
rewrite the whole chain, and a page cut at its end is indistinguishable from a shorter
history unless the reader compares its last digest with a head published elsewhere.

CANONICAL FORM
--------------
The digest input is the UTF-8 encoding of the JSON Canonicalization Scheme (RFC 8785)
serialisation of the object ``{"admitted_at", "observation", "previous_digest",
"sequence"}``, after mapping values to JSON as follows:

* a record (dataclass) becomes an object of its fields;
* an enumeration becomes its value;
* a timestamp MUST be timezone-aware and becomes the string
  ``YYYY-MM-DDTHH:MM:SS.ffffffZ``, converted to UTC, always with six fraction digits;
* a decimal becomes a string in plain notation (no exponent), keeping its recorded digits;
* a tuple or list becomes an array; a set becomes an array sorted by the UTF-8 bytes of
  each element's canonical serialisation;
* an integer becomes an exact decimal integer token (RFC 8785 limits integers to 2**53;
  this form writes larger integers exactly rather than rounding them);
* a float becomes the RFC 8785 number form (ECMAScript ``Number.prototype.toString``);
  NaN and infinities are refused.

Object keys are sorted by their UTF-16 code units and strings are escaped as RFC 8785
requires. The rules are defined on the record values, so another language binding can
reproduce the digest; ``tests`` carry fixed vectors to check against.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum

from harness_sdk.substitution.observability.models import (
    Observation,
    ObservationCursor,
    RecordedObservation,
)

#: ``previous_digest`` of the first record a provider ever admits.
GENESIS_DIGEST = "0" * 64


def _format_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise TypeError("a record timestamp must be timezone-aware to be canonicalised")
    utc = value.astimezone(UTC)
    return (
        f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}T"
        f"{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}.{utc.microsecond:06d}Z"
    )


def _format_decimal(value: Decimal) -> str:
    if not value.is_finite():
        raise TypeError("a record decimal must be finite to be canonicalised")
    return format(value, "f")


def _format_float(value: float) -> str:
    """ECMAScript ``Number.prototype.toString``, as RFC 8785 section 3.2.2.3 requires."""
    if math.isnan(value) or math.isinf(value):
        raise TypeError("NaN and infinities have no canonical form")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    # repr gives the shortest round-tripping digits, which is what ECMAScript uses.
    _, digit_tuple, exponent = Decimal(repr(abs(value))).as_tuple()
    if not isinstance(exponent, int):  # pragma: no cover - finite values only
        raise TypeError("NaN and infinities have no canonical form")
    all_digits = "".join(str(d) for d in digit_tuple)
    digits = all_digits.rstrip("0")
    trailing = len(all_digits) - len(digits)
    k = len(digits)
    n = exponent + trailing + k  # value == 0.digits * 10**n
    if k <= n <= 21:
        text = digits + "0" * (n - k)
    elif 0 < n <= 21:
        text = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        text = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits[0] + ("." + digits[1:] if k > 1 else "")
        text = f"{mantissa}e{'+' if e > 0 else '-'}{abs(e)}"
    return sign + text


def _utf16_key(key: str) -> bytes:
    return key.encode("utf-16-be")


def _serialise(value: object) -> str:
    """RFC 8785 serialisation of a value already mapped to JSON types."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_float(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(_serialise(item) for item in value) + "]"
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda item: _utf16_key(item[0]))
        return "{" + ",".join(
            json.dumps(key, ensure_ascii=False) + ":" + _serialise(item) for key, item in items
        ) + "}"
    raise TypeError(f"cannot serialise {type(value).__name__}")


def _canonical(value: object) -> object:
    if value is None or isinstance(value, bool | int | str | float):
        return value
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, datetime):
        return _format_timestamp(value)
    if isinstance(value, Decimal):
        return _format_decimal(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _canonical(getattr(value, item.name)) for item in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        mapped: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("record mapping keys must be strings to be canonicalised")
            mapped[key] = _canonical(item)
        return mapped
    if isinstance(value, frozenset | set):
        encoded = [_canonical(item) for item in value]
        return sorted(encoded, key=lambda item: _serialise(item).encode("utf-8"))
    if isinstance(value, tuple | list):
        return [_canonical(item) for item in value]
    raise TypeError(f"cannot canonicalise {type(value).__name__} for a record digest")


def canonical_bytes(
    cursor: ObservationCursor,
    observation: Observation,
    admitted_at: datetime,
    previous_digest: str,
) -> bytes:
    """The exact bytes a record digest is computed over (see CANONICAL FORM)."""
    document = {
        "admitted_at": _canonical(admitted_at),
        "observation": _canonical(observation),
        "previous_digest": previous_digest,
        "sequence": cursor.sequence,
    }
    return _serialise(document).encode("utf-8")


def record_digest(
    cursor: ObservationCursor,
    observation: Observation,
    admitted_at: datetime,
    previous_digest: str,
) -> str:
    """The SHA-256 digest, in lowercase hex, of one record in canonical form."""
    return hashlib.sha256(
        canonical_bytes(cursor, observation, admitted_at, previous_digest)
    ).hexdigest()


def chain_record(
    cursor: ObservationCursor,
    observation: Observation,
    admitted_at: datetime,
    previous_digest: str,
) -> RecordedObservation:
    """Build a chained :class:`RecordedObservation` following ``previous_digest``."""
    return RecordedObservation(
        cursor=cursor,
        observation=observation,
        admitted_at=admitted_at,
        digest=record_digest(cursor, observation, admitted_at, previous_digest),
        previous_digest=previous_digest,
    )


@dataclass(frozen=True, slots=True)
class ChainVerification:
    """The outcome of verifying a sequence of chained records."""

    valid: bool
    verified_count: int
    first_invalid_sequence: int | None = None
    reason: str | None = None


def verify_record_chain(
    records: Iterable[RecordedObservation],
    *,
    anchor: str | None = None,
    expected_head: str | None = None,
) -> ChainVerification:
    """Verify that ``records``, in the order given, form an unbroken hash chain.

    ``anchor`` is the digest the first record must follow: ``GENESIS_DIGEST`` for a chain
    read from its start, or the last digest the reader already trusts. Without an anchor,
    the first record's own ``previous_digest`` is accepted and only the inside of the page
    is verified, which is what a reader can do after a retention gap.

    ``expected_head`` is a digest published independently of the page (for example the
    provider's latest digest, recorded elsewhere). When given, the page's last digest must
    equal it, which detects records cut from the page's end. Without it, a page that ends
    early verifies, because the chain alone cannot tell a cut page from a shorter history.

    Verification stops at the first broken record and reports its sequence.
    """
    expected_previous = anchor
    last_sequence: int | None = None
    count = 0
    for record in records:
        sequence = record.cursor.sequence
        if record.digest is None or record.previous_digest is None:
            return ChainVerification(False, count, sequence, "record carries no digest")
        if last_sequence is not None and sequence <= last_sequence:
            return ChainVerification(False, count, sequence, "sequence does not ascend")
        if expected_previous is not None and record.previous_digest != expected_previous:
            return ChainVerification(
                False, count, sequence, "previous_digest does not match the preceding record"
            )
        recomputed = record_digest(
            record.cursor, record.observation, record.admitted_at, record.previous_digest
        )
        if recomputed != record.digest:
            return ChainVerification(False, count, sequence, "digest does not match the record")
        expected_previous = record.digest
        last_sequence = sequence
        count += 1
    if expected_head is not None:
        final = expected_previous if count else anchor
        if final != expected_head:
            return ChainVerification(
                False,
                count,
                last_sequence,
                "the page does not end at the expected head digest",
            )
    return ChainVerification(True, count)


__all__ = [
    "GENESIS_DIGEST",
    "ChainVerification",
    "canonical_bytes",
    "chain_record",
    "record_digest",
    "verify_record_chain",
]
