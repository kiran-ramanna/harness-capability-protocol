"""Rewrite semantics: how a changed tool input or model artifact is expressed.

Every rewrite in this contract is a **full replacement**. ``ToolAuthorization.effective_arguments``
is the complete argument object the tool will receive, and a ``REPLACE`` content decision
carries the complete replacement artifact. A reader never has to know what the original was
to know what will run.

Hook systems spell a rewrite two ways. Some return the complete new input and replace the
original with it; others return a partial object that is shallow-merged over the original,
so a key the hook omits keeps its original value. The two look alike on the page and
differ exactly when a hook omits a key, which is when the difference matters.

:func:`to_replacement` is the one place the two are reconciled. A binding that receives a
merge-style rewrite normalises it here and then reports a full replacement, so the
contract never carries a partial object whose meaning depends on how it will be applied.
A merge can add or change top-level keys but cannot remove one; a rewrite that needs to
remove a key must be expressed as a replacement.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType


class RewriteMode(StrEnum):
    """How a rewrite returned by a hook or policy engine is applied to the original."""

    #: The returned object is the complete new input.
    REPLACE = "replace"
    #: The returned object is shallow-merged over the original; omitted keys are kept.
    MERGE = "merge"


def to_replacement(
    original: Mapping[str, object],
    update: Mapping[str, object],
    mode: RewriteMode,
) -> Mapping[str, object]:
    """Normalise a rewrite to the full replacement the contract carries.

    Neither argument is mutated, and the result is read-only. ``MERGE`` is shallow: a
    nested object in ``update`` replaces the original's nested object rather than being
    merged into it, which is how the surveyed merge-style hooks behave.
    """
    if not isinstance(mode, RewriteMode):
        raise ValueError("mode must be a RewriteMode")
    supplied: tuple[object, object] = (original, update)
    if not all(isinstance(item, Mapping) for item in supplied):  # untyped callers
        raise ValueError("original and update must be mappings")
    if mode is RewriteMode.REPLACE:
        return MappingProxyType(dict(update))
    merged = dict(original)
    merged.update(update)
    return MappingProxyType(merged)


__all__ = ["RewriteMode", "to_replacement"]
