"""Pointing at content that lives somewhere else, and saying for how long.

Two dimensions had already built a reference to offloaded content before this module
existed. ``federation.tool_ecosystem`` had ``ToolArtifactReference`` --
``artifact_id``, ``locator``, ``media_type``, ``original_characters`` -- for a tool
result too large to inline. ``substitution.memory_management`` had
``CompactionArtifact`` -- ``artifact_id``, ``kind``, ``locator``, ``source_entry_ids``
-- for history displaced by compaction. Same shape, same job, two vocabularies.

The field layout was never the interesting part. **The interesting part is that only
one of them said how long the locator keeps resolving**, and it said so in prose:
``memory_management`` promises offloaded material "remains reloadable" and becomes
durable after ``save_session``. ``tool_ecosystem`` said nothing at all -- despite that
dimension knowing perfectly well how to express expiry, since ``ToolApprovalRequest``
and ``ToolAuthorization`` both carry ``expires_at_ms``.

A reference whose lifetime is unstated is a reference a consumer cannot safely keep. It
either copies content it did not need to copy, or it stores a locator that quietly stops
resolving -- and which of those happens depends on the provider, which is exactly the
kind of thing a capability contract exists to stop depending on.

So this module carries :class:`ArtifactLifetime` as a required term, not an optional
annotation. Everything else here is the small shared core that both records already
agreed on.

Direction of dependency: dimensions import this. This imports no dimension.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "ArtifactLifetime",
    "ArtifactReference",
]


class ArtifactLifetime(StrEnum):
    """How long an artifact's locator is guaranteed to keep resolving.

    A floor, not a promise of deletion. ``SESSION`` means "at least until the session
    ends"; a provider that keeps it longer is still conforming. Consumers must not
    infer that an artifact is *gone* once its lifetime elapses -- only that they may
    no longer rely on it.

    Ordered narrowest to widest, which :meth:`outlives` depends on.
    """

    TURN = "turn"
    SESSION = "session"
    DURABLE = "durable"

    @property
    def rank(self) -> int:
        """Position in the widening order, for comparison."""
        return _LIFETIME_ORDER.index(self)

    def outlives(self, other: ArtifactLifetime) -> bool:
        """Whether this lifetime is *strictly* wider than ``other``."""
        return self.rank > other.rank

    def covers(self, required: ArtifactLifetime) -> bool:
        """Whether this lifetime is sufficient where ``required`` is needed.

        The question a consumer actually asks. ``covers`` is reflexive where
        :meth:`outlives` is not: an artifact that lives for the session covers a
        requirement for the session.
        """
        return self.rank >= required.rank


_LIFETIME_ORDER: tuple[ArtifactLifetime, ...] = (
    ArtifactLifetime.TURN,
    ArtifactLifetime.SESSION,
    ArtifactLifetime.DURABLE,
)


@dataclass(frozen=True)
class ArtifactReference:
    """A stable identity, somewhere to fetch it, what it is, and how long it lasts.

    The shared core of ``ToolArtifactReference`` and ``CompactionArtifact``. Both keep
    their own dimension-specific fields -- retained character counts belong to tool
    results and source-entry lineage belongs to compaction -- and both project to this
    via ``as_reference()``, so a host holding either can answer the questions common to
    both without knowing which dimension produced it.

    ``locator`` is opaque here on purpose. Whether it is a URL, a filesystem path or a
    content hash is the storage provider's business; requiring a scheme would make this
    module an opinion about storage, which it is not.
    """

    artifact_id: str
    locator: str
    media_type: str
    lifetime: ArtifactLifetime

    def __post_init__(self) -> None:
        # Widened to `object` first: these guard against callers that are not
        # type-checked, and mypy would otherwise call the check redundant on the
        # strength of the annotation.
        for name in ("artifact_id", "locator", "media_type"):
            value: object = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    f"ArtifactReference.{name} must be a non-empty string"
                )
        lifetime: object = self.lifetime
        if not isinstance(lifetime, ArtifactLifetime):
            raise ValueError(
                "ArtifactReference.lifetime must be an ArtifactLifetime"
            )

    def covers(self, required: ArtifactLifetime) -> bool:
        """Whether this artifact may be relied on for ``required``."""
        return self.lifetime.covers(required)
