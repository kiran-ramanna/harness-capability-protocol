"""Provenance for behaviour migrated out of an origin code base.

A unit that is migrated rather than imported should say where it came from. This module is
the machine-readable form of that statement; the prose form lives in each unit's docstring.

This module is an optional utility for implementers. It is not part of the binding defined
in ``SPEC.md`` and no conformance level requires it.

**Why a record and not just a comment.** Migrated code and re-implemented code look
identical on the page; the only thing that distinguishes them is a checkable claim about
origin. A comment cannot be checked. :class:`MigratedFrom` can, by a drift check that
recomputes the digest against the origin at the pinned commit.

**What a digest is and is not.** ``source_digest`` fixes the *upstream* text of the named
symbols at ``source_commit``. It says nothing about the migrated copy — migrated units are
expected to differ, because cutting infrastructure and fixing defects is the point. Its job
is to detect the origin moving underneath the copy.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass, field

__all__ = ["MigratedFrom", "digest_symbols", "extract_symbols"]


@dataclass(frozen=True, slots=True)
class MigratedFrom:
    """Where a migrated unit came from, what was removed, and what was repaired.

    Declared as a module-level ``MIGRATED_FROM`` so it can be discovered without importing
    anything origin-shaped.
    """

    source_path: str
    """Path within the origin repository, e.g. ``pkg/utils/custom_logging.py``."""

    source_commit: str
    """The origin commit this was taken from. Full sha — an abbreviation is ambiguous."""

    symbols: tuple[str, ...]
    """Top-level symbols taken from ``source_path``, by name."""

    source_digest: str
    """Digest of those symbols' upstream text at ``source_commit``. See module docstring."""

    cut: tuple[str, ...] = field(default_factory=tuple)
    """Infrastructure removed so the unit could leave the origin.

    Removing an ambient read is a behaviour change even when the code looks the same
    afterwards, so it is recorded rather than left to be inferred from a diff.
    """

    fixed: tuple[str, ...] = field(default_factory=tuple)
    """Genuine defects in the **origin** repaired during migration, each also in a delta report.

    Kept separate from :attr:`cut` deliberately. Cuts are forced by the move; fixes are
    choices, and a choice nobody wrote down is indistinguishable from drift even when it
    is an improvement.

    **Reserved for defects that are wrong in the origin's own terms**, reproducible against the
    origin without reference to the migrated copy. A change needed only because the copy renamed
    or restructured something is not a defect in the origin and belongs in :attr:`added`.
    """

    added: tuple[str, ...] = field(default_factory=tuple)
    """Behaviour the migrated copy needs that the origin had no reason to have.

    The origin is not wrong; the new context simply differs. Recorded so these changes are
    visible as divergence without being misfiled as upstream defects.
    """

    retired_at: str | None = None
    """The upstream commit at which ``source_path`` ceased to exist, if it has.

    **Not a way to silence the drift check.** A record with this set makes a stronger claim
    than one without: the origin existed at :attr:`source_commit`, and upstream removed it at
    a named commit, so the migrated copy is now the only surviving implementation of that
    behaviour. A drift check should verify both halves — present at the pin, absent at the
    retirement commit — so a wrong ``retired_at`` fails rather than passing quietly.

    This field exists so that a genuine retirement can be recorded as a checked claim, rather
    than forcing a choice between deleting working, fidelity-tested behaviour and leaving a
    permanently red tripwire nobody reads. Compare against a commit that is a descendant of the
    pin, never an ancestor: symbols that did not yet exist at an older commit would otherwise
    read as "deleted".
    """


def extract_symbols(source: str, symbols: tuple[str, ...], *, origin: str = "<upstream>") -> str:
    """Return the source text of ``symbols``, normalised for hashing.

    Only top-level statements are considered: a symbol nested inside a class or function is
    reported missing rather than silently matched, because a same-named inner definition is
    a different thing and treating it as equivalent would defeat the check.

    Two subtleties, both of which are ways a naive version misses real upstream changes:

    **Decorators are included.** ``ast.get_source_segment`` on a ``FunctionDef`` starts at
    the ``def`` line, so a change from ``@cache`` to ``@lru_cache(maxsize=1)`` — or the
    removal of a decorator entirely — would not alter the digest even though behaviour
    changed. The segment is therefore taken from the first decorator line.

    **Every binding of a name is captured, not just the first.** A module that assigns
    ``X = ...`` and later rebinds or augments ``X`` has two statements that determine its
    value; hashing only the first would miss an upstream edit to the second. Statements are
    emitted in source order, and ``AugAssign`` counts as a binding.

    Whole source lines are taken, so a trailing inline comment on the last statement is
    included where ``ast.get_source_segment`` would truncate before it. That makes the
    digest sensitive to comment-only edits upstream. Kept deliberately: a false positive
    costs one human glance, a false negative means migrated code silently rots.

    Raises ``LookupError`` naming every missing symbol at once — resolving them one failure
    at a time when upstream reorganises a module is needless work.
    """
    tree = ast.parse(source, origin)
    lines = source.splitlines()

    def segment(node: ast.stmt) -> str:
        start = node.lineno
        decorators = getattr(node, "decorator_list", None)
        if decorators:
            start = min(start, min(d.lineno for d in decorators))
        end = node.end_lineno or start
        return "\n".join(lines[start - 1 : end])

    found: set[str] = set()
    collected: list[str] = []
    for node in tree.body:
        names: list[str] = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]

        if any(name in symbols for name in names):
            collected.append(segment(node))
            found.update(name for name in names if name in symbols)

    missing = [name for name in symbols if name not in found]
    if missing:
        raise LookupError(
            f"{origin}: symbols no longer present at top level: {', '.join(missing)}. "
            "Upstream removed or reorganised them; re-migrate deliberately rather than "
            "loosening this check."
        )

    return "\n".join(collected)


def digest_symbols(source: str, symbols: tuple[str, ...], *, origin: str = "<upstream>") -> str:
    """Digest the upstream text of ``symbols``.

    Whitespace at line ends and trailing blank lines are normalised away so that a
    reformatting commit upstream does not masquerade as a behaviour change. Anything more
    aggressive would start hiding real edits.
    """
    text = extract_symbols(source, symbols, origin=origin)
    normalised = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()
