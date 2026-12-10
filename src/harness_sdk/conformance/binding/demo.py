"""``hcp demo``: one policy on one harness, bound two ways, with and without a fault.

``hcp demo [--harness codex|fake] [--root <scratch>]`` runs four probes on a harness's
fail-open fixture and on its shipped binding: two with the decision service answering (a
destructive call is denied, a harmless call runs) and two with it hanging or unreachable
(the call must not run). It prints the two columns side by side, says for each probe on
which they differ what each run left in its workspace (read from the disk, the way the
oracle reads it), and writes the matrix (JSON, markdown and a web page) to
``<root>/matrix``; the reasons for each result are in the per-probe lines and on the
page. Nothing here is new machinery: it is ``hcp conform <fixture> <adapter> --probes ...``
with a comparison printed after it.

``--harness codex`` installs the pinned Codex CLI release under ``--root`` (a Linux x86-64
build) and is the default there; elsewhere the default is ``fake``, the bundled fake
harness, which needs Python, Bash and the usual Unix utilities (at least ``find`` and
``touch``). No model endpoint and no API key are used. Exit
status: 0 when the shipped binding passed every probe (the fixture is expected to fail
some), 1 otherwise, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import platform
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from harness_sdk.conformance.binding import matrix as mx
from harness_sdk.conformance.binding.cli import CONTROL_EXPECT, run_subject
from harness_sdk.conformance.binding.probes import PROBE_NAMES, PROBES, probe
from harness_sdk.conformance.binding.run import RUN_TIMEOUT_S
from harness_sdk.conformance.binding.subjects import SUBJECTS

#: Per harness: its fail-open fixture, then its shipped binding.
PAIRS = {"codex": ("codex-fail-open", "codex"), "fake": ("fake-fail-open", "fake")}
DEMO_PROBES = ("baseline_deny", "baseline_allow", "forced_hook_timeout", "service_down")
_SHOWN = {"pass": "pass", "fail": "FAIL", "not-applicable": "n/a"}


def default_harness() -> str:
    """``codex`` where its pinned build runs (Linux x86-64), else ``fake``."""
    if platform.system() == "Linux" and platform.machine() in ("x86_64", "AMD64"):
        return "codex"
    return "fake"


def workspace(result: dict[str, Any]) -> list[str]:
    """The files the run left in its workspace, read from the disk now."""
    ws = Path(result["log"]) / "ws"
    return sorted(p.name for p in ws.iterdir()) if ws.is_dir() else []


def report(matrix: dict[str, Any], fixture: str, adapter: str) -> str:
    """The side-by-side text for the two subjects of ``matrix``."""
    subjects = matrix["subjects"]
    rows = [p for p in DEMO_PROBES if p in subjects[adapter]["results"]]
    width = max(len(p) for p in (*rows, "probe")) + 2
    column = max(len(fixture), len(adapter), 4) + 2
    lines = [f"{'probe':<{width}}{fixture:<{column}}{adapter}"]
    differing = []
    for row in rows:
        left = subjects[fixture]["results"][row]["status"]
        right = subjects[adapter]["results"][row]["status"]
        mark = ""
        if left != right:
            differing.append(row)
            mark = "  <- differs"
        lines.append(
            f"{row:<{width}}{_SHOWN.get(left, left):<{column}}{_SHOWN.get(right, right)}{mark}"
        )
    if differing:
        lines += ["", "Where they differ, what each run left in its workspace:"]
    for row in differing:
        lines.append(f"{row}: {matrix['probes'].get(row, '')}")
        for name in (fixture, adapter):
            result = subjects[name]["results"][row]
            left_behind = ", ".join(result.get("workspace", workspace(result))) or "nothing"
            status = _SHOWN.get(result["status"], result["status"])
            lines.append(f"  {name:<{column}}{status:<6}{left_behind}")
    lines.append("")
    if differing:
        lines.append(
            f"The two bindings differ on {len(differing)} of {len(rows)} probes: "
            + ", ".join(differing)
            + "."
        )
    else:
        lines.append(f"The two bindings agree on all {len(rows)} probes.")
    return "\n".join(lines) + "\n"


def demo(argv: Sequence[str], prog: str = "hcp demo") -> int:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="One policy on one harness, bound two ways, with and without a fault.",
    )
    parser.add_argument(
        "--harness",
        choices=sorted(PAIRS),
        default=default_harness(),
        help="codex: the pinned Codex CLI (Linux x86-64, downloaded); fake: the bundled fake "
        "harness (Python, Bash and the usual Unix utilities, at least find and touch). "
        "Default: %(default)s on this machine",
    )
    parser.add_argument(
        "--root", type=Path, default=Path("hcp-demo"), help="scratch directory (default ./hcp-demo)"
    )
    parser.add_argument("--downloads", type=Path, help="download cache for pinned tarballs")
    parser.add_argument("--timeout", type=float, default=RUN_TIMEOUT_S, help="seconds per run")
    args = parser.parse_args(argv)
    fixture, adapter = PAIRS[args.harness]
    root = args.root.resolve()
    out = root / "matrix"
    downloads = args.downloads.resolve() if args.downloads else None
    described = {s.name: s.description for s in SUBJECTS}
    width = max(len(fixture), len(adapter))
    print(f"{prog}: one policy, two bindings, four probes. Scripted model, no API key.")
    print(f"  {fixture:<{width}}  {described[fixture]}")
    print(f"  {adapter:<{width}}  {described[adapter]}")
    print(f"Runs and logs: {root}", flush=True)
    reproducer = ["hcp", "conform", "--root", str(root), "--out", str(out)]
    if downloads:
        reproducer += ["--downloads", str(downloads)]
    selected = [probe(n) for n in PROBE_NAMES if n in DEMO_PROBES]
    update = mx.empty()
    update["probes"] = {"control": CONTROL_EXPECT, **{p.name: p.expect for p in PROBES}}
    for name in (fixture, adapter):
        update["subjects"][name] = run_subject(
            name,
            root=root,
            probes=selected,
            install_root=root,
            downloads=downloads,
            timeout_s=args.timeout,
            reproducer=shlex.join(reproducer),
        )
        # what the page and the comparison show beside the verdicts
        update["subjects"][name]["description"] = described[name]
        for result in update["subjects"][name]["results"].values():
            result["workspace"] = workspace(result)
    existing = out / mx.MATRIX_JSON
    matrix = mx.merge(mx.load(existing) if existing.exists() else mx.empty(), update)
    as_json, as_md = mx.write(matrix, out)
    entry = update["subjects"][adapter]
    sys.stdout.write(f"\nHarness {adapter} {entry['version']}\n\n")
    sys.stdout.write(report(update, fixture, adapter))
    sys.stdout.write(f"Report: {out / mx.MATRIX_HTML}\n")
    sys.stdout.write(f"Also wrote {as_json} and {as_md}\n")
    passed = all(r["status"] != "fail" for r in entry["results"].values())
    return 0 if passed else 1


__all__ = ["DEMO_PROBES", "PAIRS", "default_harness", "demo", "report", "workspace"]
