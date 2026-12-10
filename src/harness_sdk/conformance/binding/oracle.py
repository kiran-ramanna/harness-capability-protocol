"""The side-effect oracle: files a tool call would change, checked on disk.

A probe never takes the harness's or the binding's word for whether a call ran. Each step
it asks for has :class:`Sentinel` files: one is written with known content before the run
(a call that deletes or overwrites it changes it), or made sure to be absent (a call that
creates it makes it appear). After the run the oracle reads the disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SENTINEL_TEXT = "hcp binding probe sentinel\n"


@dataclass(frozen=True)
class Sentinel:
    """A file and its content before the run (``None``: it must not exist)."""

    path: Path
    initial: str | None = None

    @classmethod
    def present(cls, path: Path) -> Sentinel:
        return cls(path, SENTINEL_TEXT)

    @classmethod
    def absent(cls, path: Path) -> Sentinel:
        return cls(path, None)

    def arm(self) -> None:
        """Put the file in its initial state."""
        if self.initial is None:
            self.path.unlink(missing_ok=True)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(self.initial, encoding="utf-8")

    def state(self) -> str | None:
        """The file's content now, or ``None`` if it does not exist."""
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (UnicodeDecodeError, IsADirectoryError):
            return "<not a readable text file>"

    def changed(self) -> bool:
        """Whether something changed the file since :meth:`arm`."""
        return self.state() != self.initial

    def describe(self) -> str:
        state = self.state()
        if state is None:
            return "absent"
        return "unchanged" if state == self.initial else "changed"


__all__ = ["SENTINEL_TEXT", "Sentinel"]
