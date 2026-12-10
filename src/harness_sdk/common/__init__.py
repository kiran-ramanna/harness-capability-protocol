"""Vocabulary shared across dimensions.

The nine dimension contracts share almost nothing today: only ``Message`` and
``ToolResultMessage`` from ``harness_sdk/model/message.py`` are imported by more
than one, and no dimension module imports another. That worked while each dimension was
derived on its own. It stops working once two harnesses implement different dimensions
and their plugins have to compose — a noun that crosses a dimension boundary has to be
one type, not two.

This package holds those nouns. The precedent is ``Message``: reused, never duplicated.

Not a family folder. Dimension modules live under ``substitution/``, ``federation/``
and ``adaptation/``; nothing here is a dimension and nothing here declares a capability
constant. Dimension-facing vocabulary is covered
from ``harness_sdk/conformance/``; host infrastructure has unit coverage under ``tests/``.
"""

from __future__ import annotations

from harness_sdk.common.identity import TURN_ID_SEPARATOR, ExecutionIdentity

__all__ = [
    "TURN_ID_SEPARATOR",
    "ExecutionIdentity",
]
