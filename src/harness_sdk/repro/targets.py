"""Reproduction targets: one function per table, registered by tier.

A target is a function from a :class:`Context` to a :class:`Table`, registered with
:func:`target`::

    @target("my_table", tier=0, description="what the table shows")
    def my_table(ctx: Context) -> Table:
        return Table("Title", ("column", ...), (("cell", ...), ...))

That is the whole change needed to add a table: :func:`run_tier` finds it, gives it an
empty scratch directory, and writes ``<name>.md`` and ``<name>.csv`` to the output
directory. Tier 0 needs Python, Bash and the usual Unix utilities such as ``find`` and
``touch`` (no model, no network); tier 1 rebuilds tables from recorded runs; tier 2 calls a
live OpenAI-compatible endpoint.

A tier-1 target names its inputs and its outputs::

    @target("my_run", tier=1, description="...", inputs=("my_run",),
            outputs=("my_run_levels", "my_run_contrasts"))
    def my_run(ctx: Context) -> dict[str, Table]:
        run = ctx.input("my_run")          # the sealed folder <input root>/my_run, checked
        return {"my_run_levels": ..., "my_run_contrasts": ...}

Inputs are folders under the input root (``hcp-repro run --cassettes DIR``), sealed with
``hcp-repro seal`` (:mod:`~harness_sdk.repro.inputs`); a target with several outputs
returns one table per output name, written as ``<output>.md`` and ``<output>.csv``. A
target may live outside the library, next to the experiment it reports on:
``hcp-repro --targets FILE`` imports ``FILE`` (:func:`load_targets`) before running.

Tables must be deterministic: the same library gives byte-identical files. Put no
timestamps, durations or absolute paths in a table; :func:`run_tier` logs those instead.
A target reports a problem it found (a test that failed, a probe that should have
passed) in :attr:`Table.problems`; the table is still written and the run fails.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import redirect_stderr
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from harness_sdk.repro.inputs import InputSet, open_inputs

TIERS = (0, 1, 2)
#: The default tier-1 input root, relative to the repository root (git-ignored).
DEFAULT_INPUTS = Path("repro") / "cassettes"
#: Environment variables that switch on tests needing real harnesses; tier 0 clears them.
LIVE_TEST_SWITCHES = ("HCP_CONFORM_E2E", "HCP_ADAPTER_E2E")


@dataclass(frozen=True, slots=True)
class Table:
    """One regenerated table. Cells are strings; ``notes`` are printed under the table."""

    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    notes: tuple[str, ...] = ()
    problems: tuple[str, ...] = field(default=(), compare=False)

    def __post_init__(self) -> None:
        for row in self.rows:
            if len(row) != len(self.columns):
                width = len(self.columns)
                raise ValueError(f"{self.title}: row {row!r} does not have {width} cells")


@dataclass(frozen=True, slots=True)
class Context:
    """What a target gets: the repository root, an empty scratch directory, the data cache
    and the tier-1 input root."""

    root: Path
    scratch: Path
    cache: Path
    inputs: Path | None = None

    def input(self, name: str) -> InputSet:
        """The sealed input folder ``name`` under the input root, checked against its index
        (raises :class:`~harness_sdk.repro.inputs.InputError`)."""
        return open_inputs(self.inputs or self.root / DEFAULT_INPUTS, name)


#: What a target's function returns: one table, or one table per declared output.
Built = Table | Mapping[str, Table]


_Build = TypeVar("_Build", bound=Callable[[Context], Built])


@dataclass(frozen=True, slots=True)
class Target:
    name: str
    tier: int
    description: str
    build: Callable[[Context], Built]
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()

    @property
    def tables(self) -> tuple[str, ...]:
        """The table names this target writes: its outputs, or its own name."""
        return self.outputs or (self.name,)


#: Every registered target by name, in registration order.
REGISTRY: dict[str, Target] = {}


def target(
    name: str,
    *,
    tier: int,
    description: str,
    inputs: Sequence[str] = (),
    outputs: Sequence[str] = (),
    registry: dict[str, Target] | None = None,
) -> Callable[[_Build], _Build]:
    """Register the decorated function as the target ``name`` of ``tier``.

    ``inputs`` names the input folders a tier-1 target reads (under the input root);
    ``outputs`` names its tables when it writes more than one (default: ``name``).
    """
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {TIERS}")
    if inputs and tier != 1:
        raise ValueError("only tier-1 targets read input folders")
    if len(set(outputs)) != len(outputs):
        raise ValueError(f"target {name!r} repeats an output name")
    book = REGISTRY if registry is None else registry

    def register(build: _Build) -> _Build:
        if name in book:
            raise ValueError(f"target {name!r} is already registered")
        taken = {t for item in book.values() for t in item.tables}
        clash = sorted(taken & set(outputs or (name,)))
        if clash:
            raise ValueError(f"target {name!r}: table name(s) {clash} are already written")
        book[name] = Target(name, tier, description, build, tuple(inputs), tuple(outputs))
        return build

    return register


def load_targets(path: Path) -> list[str]:
    """Import the Python file ``path`` so its :func:`target` decorators register; the
    names it added. Lets a project keep a table builder next to its experiment (for
    ``hcp-repro --targets FILE``). Raises :class:`ImportError` if the file cannot be
    loaded; whatever the file raises propagates."""
    path = Path(path)
    if not path.is_file():
        raise ImportError(f"no such file: {path}")
    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:12]
    module_name = f"hcp_repro_targets_{path.stem}_{digest}"
    if module_name in sys.modules:
        return []
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path} as Python")
    module = importlib.util.module_from_spec(spec)
    before = set(REGISTRY)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[module_name]
        for name in set(REGISTRY) - before:
            del REGISTRY[name]
        raise
    return [name for name in REGISTRY if name not in before]


def _tables(item: Target, built: Built) -> dict[str, Table]:
    if isinstance(built, Table):
        if item.outputs and item.outputs != (item.name,):
            raise TypeError(f"returned one table, but declares outputs {list(item.outputs)}")
        return {item.name: built}
    tables = dict(built)
    if sorted(tables) != sorted(item.tables):
        raise TypeError(f"returned tables {sorted(tables)}, declared {sorted(item.tables)}")
    return {name: tables[name] for name in item.tables}


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(table: Table, name: str, tier: int) -> str:
    """``table`` as Markdown; ``name`` is the target that regenerates it."""
    lines = [
        f"# {table.title}",
        "",
        f"Regenerated by `hcp-repro run --tier {tier}` (target `{name}`).",
        "",
        "| " + " | ".join(_cell(c) for c in table.columns) + " |",
        "|" + "---|" * len(table.columns),
    ]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in table.rows]
    if table.notes:
        lines.append("")
        lines += list(table.notes)
    return "\n".join(lines) + "\n"


def render_csv(table: Table) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(table.columns)
    writer.writerows(table.rows)
    return out.getvalue()


def write_table(
    table: Table, out: Path, name: str, tier: int, target: str | None = None
) -> list[Path]:
    """Write ``<name>.md`` and ``<name>.csv`` under ``out``; the paths written. ``target``
    is the target that regenerates the table (default: ``name``)."""
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    markdown = render_markdown(table, target or name, tier)
    for suffix, text in ((".md", markdown), (".csv", render_csv(table))):
        path = out / (name + suffix)
        path.write_bytes(text.encode("utf-8"))
        paths.append(path)
    return paths


def _shown(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def run_tier(
    tier: int,
    *,
    root: Path,
    out: Path,
    cache: Path,
    inputs: Path | None = None,
    names: Sequence[str] = (),
    registry: Mapping[str, Target] | None = None,
    log: Callable[[str], None] = print,
) -> tuple[bool, list[Target]]:
    """Run the targets of ``tier`` (or only ``names``); ``(all succeeded, targets run)``.

    ``inputs`` is the tier-1 input root (default ``<root>/repro/cassettes``).
    """
    book = REGISTRY if registry is None else registry
    targets = [t for t in book.values() if t.tier == tier and (not names or t.name in names)]
    ok = True
    for item in targets:
        started = time.monotonic()
        try:
            with tempfile.TemporaryDirectory(prefix=f"hcp-repro-{item.name}-") as scratch:
                context = Context(root=root, scratch=Path(scratch), cache=cache, inputs=inputs)
                tables = _tables(item, item.build(context))
        except Exception as error:  # noqa: BLE001 -- one broken target must not hide the rest
            ok = False
            log(f"[{item.name}] ERROR {type(error).__name__}: {error}")
            continue
        seconds = time.monotonic() - started
        rows = sum(len(table.rows) for table in tables.values())
        log(f"[{item.name}] {item.description}: {rows} rows in {seconds:.1f} s")
        for output, table in tables.items():
            for path in write_table(table, out, output, tier, item.name):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                log(f"[{item.name}]   wrote {_shown(path, root)} sha256 {digest}")
            for problem in table.problems:
                log(f"[{item.name}]   PROBLEM {problem}")
            ok = ok and not table.problems
    return ok, targets


# --- tier 0 ---------------------------------------------------------------------------


@target(
    "kit_summary",
    tier=0,
    description="conformance kit: tests and outcomes per suite",
)
def kit_summary(ctx: Context) -> Table:
    """Run the conformance kit in a child process and count tests and outcomes per suite."""
    out = ctx.scratch / "kit.json"
    env = {k: v for k, v in os.environ.items() if k not in LIVE_TEST_SWITCHES}
    # The child must import the same library as this process, wherever that came from.
    here = str(Path(__file__).resolve().parents[2])
    path = [here, *(p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and p != here)]
    env.update(
        PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.pathsep.join(path), TMPDIR=str(ctx.scratch)
    )
    done = subprocess.run(
        [sys.executable, "-m", "harness_sdk.repro.kit", str(out)],
        cwd=ctx.scratch,
        env=env,
        capture_output=True,
        text=True,
        timeout=3600,
        check=False,
    )
    if done.returncode != 0 or not out.is_file():
        tail = (done.stderr or done.stdout).strip().splitlines()[-5:]
        raise RuntimeError(f"the kit runner exited {done.returncode}: {' / '.join(tail)}")
    suites: dict[str, dict[str, int]] = json.loads(out.read_text(encoding="utf-8"))["suites"]
    keys = ("tests", "passed", "failed", "errors", "skipped", "fixture_errors")
    rows = [(name, *(str(counts[k]) for k in keys)) for name, counts in suites.items()]
    totals = {k: sum(c[k] for c in suites.values()) for k in keys}
    rows.append(("total", *(str(totals[k]) for k in keys)))
    problems = []
    for name, counts in suites.items():
        bad = counts["failed"] + counts["errors"] + counts["fixture_errors"]
        if bad:
            problems.append(f"{name}: {bad} failed or errored")
    notes = (
        "Each `test_*.py` module of `harness_sdk.conformance` is one suite. Tests that need "
        "real harnesses run only with `HCP_CONFORM_E2E=1` or `HCP_ADAPTER_E2E=1`; tier 0 "
        "clears both, so the skipped column includes those tests.",
    )
    return Table(
        "Conformance kit: tests per suite",
        ("Suite", "Tests", "Passed", "Failed", "Errors", "Skipped", "Fixture errors"),
        tuple(rows),
        notes,
        tuple(problems),
    )


#: The bundled fake harness, then its deliberately broken fixtures.
FAKE_SUBJECTS = ("fake", "fake-fail-open", "fake-ignore-deny", "fake-unseen-write")
_STATUS = {"pass": "pass", "fail": "FAIL", "not-applicable": "n/a"}


@target(
    "binding_matrix_fake",
    tier=0,
    description="binding conformance matrix: the fake harness and its broken fixtures",
)
def binding_matrix_fake(ctx: Context) -> Table:
    """Run every binding probe against the fake harness and its broken fixtures."""
    from harness_sdk.conformance.binding import cli
    from harness_sdk.conformance.binding.probes import PROBE_NAMES, PROBES
    from harness_sdk.conformance.binding.run import RUN_TIMEOUT_S

    entries: dict[str, dict[str, Any]] = {}
    for name in FAKE_SUBJECTS:
        with redirect_stderr(io.StringIO()):
            entries[name] = cli.run_subject(
                name,
                root=ctx.scratch / "runs",
                probes=list(PROBES),
                install_root=ctx.scratch / "install",
                downloads=None,
                timeout_s=RUN_TIMEOUT_S,
                reproducer="hcp conform",
            )
    expect = {"control": cli.CONTROL_EXPECT, **{p.name: p.expect for p in PROBES}}
    rows = []
    for row in ("control", *PROBE_NAMES):
        cells = []
        for name in FAKE_SUBJECTS:
            result = entries[name]["results"].get(row)
            cells.append(_STATUS.get(result["status"], result["status"]) if result else "-")
        rows.append((row, expect[row], *cells))
    problems = []
    stock = entries["fake"]["results"]
    problems += [f"fake: {p} is {r['status']}" for p, r in stock.items() if r["status"] != "pass"]
    for name in FAKE_SUBJECTS[1:]:
        results = entries[name]["results"]
        if results["control"]["status"] != "pass":
            problems.append(f"{name}: control is {results['control']['status']}")
        if not any(r["status"] == "fail" for r in results.values()):
            problems.append(f"{name}: the broken fixture failed no probe")
    notes = (
        "`fake` is the bundled stdlib fake harness (Codex hook wire), which should pass every "
        "probe. The other columns are deliberately broken fixtures that should fail the probes "
        "aimed at their flaw: `fake-fail-open` runs the call when the decision service fails, "
        "`fake-ignore-deny` ignores a deny, and `fake-unseen-write` has a file-write tool the "
        "hook never sees. The model is scripted; no endpoint is used.",
    )
    return Table(
        "Binding conformance matrix: fake harness and broken fixtures",
        ("Probe", "Expected property", *FAKE_SUBJECTS),
        tuple(rows),
        notes,
        tuple(problems),
    )


@target(
    "adapter_loc",
    tier=0,
    description="adapter lines of code per harness (tools/adapter_loc.py)",
)
def adapter_loc(ctx: Context) -> Table:
    """Adapter line counts, from the repository's ``tools/adapter_loc.py``."""
    tool = ctx.root / "tools" / "adapter_loc.py"
    spec = importlib.util.spec_from_file_location("hcp_repro_adapter_loc", tool)
    if spec is None or spec.loader is None or not tool.is_file():
        raise FileNotFoundError(f"{_shown(tool, ctx.root)} not found under the repository root")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = []
    for component, row in module.table().items():
        cells = (str(row["kind"]), str(len(row["files"])), str(row["lines"]), str(row["code"]))
        rows.append((component, *cells))
    notes = (
        "A harness adapter is everything under `src/harness_sdk/adapters/<harness>/`; the shared "
        "SDK is the modules directly under `src/harness_sdk/adapters/`, and test support is the "
        "modules only tests and demos need. `code` leaves out blank lines and whole-line comments.",
    )
    return Table(
        "Adapter lines of code",
        ("Component", "Kind", "Files", "Lines", "Code"),
        tuple(rows),
        notes,
    )


__all__ = [
    "DEFAULT_INPUTS",
    "FAKE_SUBJECTS",
    "LIVE_TEST_SWITCHES",
    "REGISTRY",
    "TIERS",
    "Built",
    "Context",
    "Table",
    "Target",
    "load_targets",
    "render_csv",
    "render_markdown",
    "run_tier",
    "target",
    "write_table",
]
