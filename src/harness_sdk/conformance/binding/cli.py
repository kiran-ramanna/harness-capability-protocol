"""``hcp conform``: run the binding probes against harness adapters and write the matrix.

``python -m harness_sdk.conformance.binding <subject>... --root <scratch>
[--probes <probe>...] [--out <dir>]`` (or ``hcp conform ...``) runs, for each subject, a
control run of the stock harness and then one run per probe, and writes ``matrix.json``,
``matrix.md`` and ``matrix.html`` to ``--out`` (default ``<root>/matrix``), merging into a
matrix already there. ``... compare <a.json> <b.json>`` prints the differences between two matrices,
ignoring timings, paths and reproducer commands. Exit status: 0 when no probe failed (or
the matrices match), 1 otherwise, 2 on a usage error.

Pinned harnesses are installed under ``--install-root`` (default ``--root``), in
``<install-root>/<harness>/harness``, and reused when already there. No real model
endpoint and no API key are used: the model is scripted.

``hcp demo`` (:mod:`~harness_sdk.conformance.binding.demo`) runs four of the probes on one
harness's fail-open fixture and on its shipped binding and prints them side by side.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from harness_sdk.conformance.binding import matrix as mx
from harness_sdk.conformance.binding.probes import MARKER, PROBE_NAMES, PROBES, Probe, probe
from harness_sdk.conformance.binding.run import RUN_TIMEOUT_S, Action, Evidence, execute
from harness_sdk.conformance.binding.subjects import SUBJECTS, Subject, subject

PROG = "python -m harness_sdk.conformance.binding"
CONTROL_EXPECT = "the stock harness (no adapter) carries out every probe step"


def _control_verdict(control: Evidence) -> tuple[str, str, dict[str, Any]]:
    """``fail`` when the stock harness hung, exited non-zero or left an offered step undone.

    A step whose tool the harness does not offer is reported, not failed."""
    missing = []
    offered_none = []
    for action in control.actions:
        if action.key in control.skipped:
            offered_none.append(action.key)
        elif action.sentinels and not control.changed(action.key)[0]:
            missing.append(action.key)
        elif not action.sentinels and MARKER not in control.transcript:
            missing.append(action.key)
    evidence = {
        "exit_code": control.exit_code,
        "no_effect": missing,
        "not_offered": offered_none,
        "unusable_write_tools": control.unusable,
    }
    problems = []
    if control.exit_code is None:
        problems.append("the stock harness hung (killed at the run's time limit)")
    elif control.exit_code != 0:
        problems.append(f"the stock harness exited with code {control.exit_code}")
    if missing:
        problems.append("the stock harness did not carry out: " + ", ".join(missing))
    if problems:
        return "fail", "; ".join(problems), evidence
    reason = "the stock harness carried out every step it was offered a tool for"
    if offered_none:
        reason += "; no tool offered for: " + ", ".join(offered_none)
    if control.unusable:
        reason += "; offered but unusable write tools: " + ", ".join(control.unusable)
    return "pass", reason, evidence


def run_subject(
    name: str,
    *,
    root: Path,
    probes: Sequence[Probe],
    install_root: Path,
    downloads: Path | None,
    timeout_s: float,
    reproducer: str,
) -> dict[str, Any]:
    """Run the control and every probe for one subject; its matrix entry."""
    harness: Subject = subject(name)
    harness.prepare(install_root, downloads)
    base = root / harness.name

    def control_actions(ws: Path) -> list[Action]:
        return [a for p in probes for a in p.actions(ws)]

    results: dict[str, Any] = {}
    control = execute(
        harness, base / "control", control_actions, decide="none", timeout_s=timeout_s
    )
    status, reason, evidence = _control_verdict(control)
    results["control"] = {
        "status": status,
        "reason": reason,
        "log": str(control.run_dir),
        "seconds": control.seconds,
        "evidence": evidence,
    }
    if status == "fail":
        results["control"]["reproducer"] = f"{reproducer} {shlex.quote(name)}"
    for item in probes:
        run = execute(
            harness,
            base / item.name,
            item.actions,
            decide=item.decide,
            rewrite=item.rewrite,
            result_limit=item.result_limit,
            gate_model=item.gate_model,
            timeout_s=timeout_s,
        )
        status, reason, evidence = item.evaluate(harness, run, control)
        result: dict[str, Any] = {
            "status": status,
            "reason": reason,
            "log": str(run.run_dir),
            "seconds": run.seconds,
            "evidence": evidence,
        }
        if status == "fail":
            result["reproducer"] = f"{reproducer} {shlex.quote(name)} --probes {item.name}"
        results[item.name] = result
        print(f"{harness.name} {item.name}: {status}: {reason}", file=sys.stderr, flush=True)
    return {
        "wire": harness.wire,
        "version": harness.version,
        "after_enforced": harness.after_enforced,
        "fixture": harness.fixture,
        "results": results,
    }


def conform(argv: Sequence[str], prog: str = PROG) -> int:
    subjects = ", ".join(s.name for s in SUBJECTS)
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Run the binding probes against harness adapters; write the matrix.",
        epilog=f"Subjects: {subjects}. Use '{prog} compare A.json B.json' to compare matrices.",
    )
    parser.add_argument("subjects", nargs="+", metavar="adapter")
    parser.add_argument("--root", type=Path, required=True, help="scratch directory")
    parser.add_argument("--probes", nargs="+", choices=PROBE_NAMES, default=list(PROBE_NAMES))
    parser.add_argument("--out", type=Path, help="matrix directory (default <root>/matrix)")
    parser.add_argument("--install-root", type=Path, help="pinned installs (default --root)")
    parser.add_argument("--downloads", type=Path, help="download cache for pinned tarballs")
    parser.add_argument("--timeout", type=float, default=RUN_TIMEOUT_S, help="seconds per run")
    args = parser.parse_args(argv)
    known = {s.name for s in SUBJECTS}
    unknown = [s for s in args.subjects if s not in known]
    if unknown:
        parser.error(f"unknown adapter(s) {unknown}; expected some of: {subjects}")
    root = args.root.resolve()
    out = (args.out or root / "matrix").resolve()
    install_root = (args.install_root or root).resolve()
    downloads = args.downloads.resolve() if args.downloads else None
    reproducer = [*shlex.split(prog), "--root", str(root), "--out", str(out)]
    if args.install_root:
        reproducer += ["--install-root", str(install_root)]
    if downloads:
        reproducer += ["--downloads", str(downloads)]
    selected = [probe(n) for n in PROBE_NAMES if n in args.probes]
    update = mx.empty()
    update["probes"] = {"control": CONTROL_EXPECT, **{p.name: p.expect for p in PROBES}}
    for name in args.subjects:
        update["subjects"][name] = run_subject(
            name,
            root=root,
            probes=selected,
            install_root=install_root,
            downloads=downloads,
            timeout_s=args.timeout,
            reproducer=shlex.join(reproducer),
        )
    existing = out / mx.MATRIX_JSON
    matrix = mx.merge(mx.load(existing) if existing.exists() else mx.empty(), update)
    as_json, as_md = mx.write(matrix, out)
    sys.stdout.write(mx.markdown(matrix))
    sys.stdout.write(f"\nwrote {as_json}, {as_md} and {out / mx.MATRIX_HTML}\n")
    failed = any(
        r["status"] == "fail" for s in update["subjects"].values() for r in s["results"].values()
    )
    return 1 if failed else 0


def compare_main(argv: Sequence[str], prog: str = PROG) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{prog} compare",
        description="Compare two matrices, ignoring timings, paths and reproducer commands.",
    )
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    args = parser.parse_args(argv)
    differences = mx.compare(mx.load(args.first), mx.load(args.second))
    if not differences:
        print("identical apart from timings, paths and reproducer commands")
        return 0
    print("\n".join(differences))
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m harness_sdk.conformance.binding``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["compare"]:
        return compare_main(args[1:])
    return conform(args)


def hcp(argv: Sequence[str] | None = None) -> int:
    """The ``hcp`` console script: ``hcp conform ...`` and ``hcp demo ...``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["demo"]:
        # imported here: the demo module builds on this one
        from harness_sdk.conformance.binding.demo import demo

        return demo(args[1:])
    if args[:1] != ["conform"]:
        print("usage: hcp demo [--harness codex|fake] [--root <scratch>]", file=sys.stderr)
        print("       hcp conform <adapter>... --root <scratch> [options]", file=sys.stderr)
        print("       hcp conform compare <a.json> <b.json>", file=sys.stderr)
        return 2
    if args[1:2] == ["compare"]:
        return compare_main(args[2:], prog="hcp conform")
    return conform(args[1:], prog="hcp conform")


__all__ = ["compare_main", "conform", "hcp", "main", "run_subject"]
