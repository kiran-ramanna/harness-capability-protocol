"""The property x harness matrix: JSON for tools, markdown and a web page for people, and a
comparison.

``matrix.json`` holds, per subject (harness), its wire name, version, whether its after
point is enforced, whether it is a deliberately broken fixture, and one result per probe:
``status`` (``pass``, ``fail`` or ``not-applicable``), ``reason``, ``log`` (the run's
directory), ``seconds``, ``evidence`` and, for a failure, a ``reproducer`` command.
``hcp demo`` adds a ``description`` to each subject and, to each result, ``workspace``: the
files the run left behind. Writing
into a directory that already holds a matrix merges into it, so harnesses can be run one
at a time. ``matrix.md`` and ``matrix.html`` render the same matrix; the page is one file
with no script and no outside resource, so it opens from disk. :func:`compare` checks two
matrices for the same results, ignoring what legitimately differs between runs: timings,
paths and reproducer commands.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from html import escape
from pathlib import Path
from typing import Any

FORMAT = "hcp-conform-matrix/1"
MATRIX_JSON = "matrix.json"
MATRIX_MD = "matrix.md"
MATRIX_HTML = "matrix.html"
#: Result fields that differ between identical runs.
VOLATILE = ("seconds", "log", "reproducer")
_CELL = {"pass": "pass", "fail": "**FAIL**", "not-applicable": "n/a"}


def empty() -> dict[str, Any]:
    return {"format": FORMAT, "probes": {}, "subjects": {}}


def load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"{path} is not a {FORMAT} matrix")
    return data


def merge(matrix: dict[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """``matrix`` with ``update``'s probes and subject results laid over it."""
    matrix["probes"].update(update.get("probes", {}))
    for name, entry in update.get("subjects", {}).items():
        current = matrix["subjects"].setdefault(name, {"results": {}})
        current.update({k: v for k, v in entry.items() if k != "results"})
        current["results"].update(entry.get("results", {}))
    return matrix


def _row_order(matrix: Mapping[str, Any]) -> list[str]:
    rows = ["control"]
    rows += [p for p in matrix["probes"] if p != "control"]
    return rows


def markdown(matrix: Mapping[str, Any]) -> str:
    subjects = matrix["subjects"]
    names = list(subjects)
    rows = _row_order(matrix)
    header = ["Probe", "Expected property"] + [
        f"{n} {subjects[n].get('version', '')}".strip() for n in names
    ]
    lines = [
        "# Binding conformance matrix",
        "",
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
    ]
    for row in rows:
        expect = matrix["probes"].get(row, "")
        cells = []
        for name in names:
            result = subjects[name]["results"].get(row)
            cells.append(_CELL.get(result["status"], result["status"]) if result else "-")
        lines.append(f"| `{row}` | {expect} | " + " | ".join(cells) + " |")
    lines.append("")
    fixtures = [n for n in names if subjects[n].get("fixture")]
    if fixtures:
        lines.append(
            "Deliberately broken fixtures (expected to fail some probes): "
            + ", ".join(f"`{n}`" for n in fixtures)
            + "."
        )
        lines.append("")
    for name in names:
        entry = subjects[name]
        after = "enforced" if entry.get("after_enforced") else "observe-only"
        lines.append(f"## {name}")
        lines.append("")
        lines.append(
            f"Harness `{entry.get('wire', name)}` {entry.get('version', '')}, after point {after}."
        )
        lines.append("")
        for row in rows:
            result = entry["results"].get(row)
            if result is None:
                continue
            lines.append(f"- `{row}`: {result['status']}. {result['reason']}.")
            lines.append(f"  Log: `{result['log']}`")
            if result.get("reproducer"):
                lines.append(f"  Reproduce: `{result['reproducer']}`")
        lines.append("")
    return "\n".join(lines)


_STYLE = """
:root { --ink: #222; --muted: #595959; --paper: #fbfbfa; --line: #d6d6d6; --head: #0072b2;
  --pass: #00694d; --pass-bg: #ddf1ea; --fail: #a33d00; --fail-bg: #fbe3d6;
  --na: #595959; --na-bg: #f0f0f0; --code-bg: #f0f0f0; }
@media (prefers-color-scheme: dark) {
  :root { --ink: #e4e6e8; --muted: #a3a9b0; --paper: #16191d; --line: #3a4048; --head: #7cc7f2;
    --pass: #5fd3a6; --pass-bg: #12372c; --fail: #ff8a5b; --fail-bg: #45210f;
    --na: #a3a9b0; --na-bg: #23272d; --code-bg: #23272d; } }
body { margin: 0 auto; padding: 24px 16px 48px; max-width: 1500px; background: var(--paper);
  color: var(--ink); font: 16px/1.5 system-ui, sans-serif; }
h1, h2 { color: var(--head); line-height: 1.25; }
h2 { margin-top: 2em; border-top: 1px solid var(--line); padding-top: 1em; }
p.lede, p.note, dd .more { color: var(--muted); }
a { color: var(--head); }
tbody th code { white-space: nowrap; }
.scroll { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid var(--line); padding: 6px 10px; text-align: left; vertical-align: top; }
td.cell { text-align: center; white-space: nowrap; }
th.subject { text-align: center; }
th.subject a { white-space: nowrap; }
tbody td:first-of-type { min-width: 20em; }
td.cell a { display: block; color: inherit; text-decoration: none; font-weight: 600; }
.pass { color: var(--pass); background: var(--pass-bg); }
.fail { color: var(--fail); background: var(--fail-bg); }
.na, .none { color: var(--na); background: var(--na-bg); }
.tag { font-size: 0.8em; font-weight: 400; color: var(--muted); display: block; }
span.pass, span.fail, span.na { padding: 1px 8px; border-radius: 4px; font-weight: 600; }
code, pre { font: 0.9em/1.45 ui-monospace, monospace; background: var(--code-bg);
  border-radius: 4px; }
code { padding: 1px 4px; overflow-wrap: anywhere; }
pre { padding: 10px; overflow-x: auto; }
dt { margin-top: 1.1em; font-weight: 600; }
dd { margin: 0.3em 0 0 0; }
dd .more { font-size: 0.92em; }
"""
_CLASS = {"pass": "pass", "fail": "fail", "not-applicable": "na"}
_LABEL = {"pass": "pass", "fail": "FAIL", "not-applicable": "n/a"}


def _anchor(subject: str, row: str) -> str:
    return f"{subject}--{row}"


def html(matrix: Mapping[str, Any]) -> str:
    """The matrix as one self-contained page: the table, then every result with its reason,
    log directory, reproducer and evidence. Each cell links to its result."""
    subjects = matrix["subjects"]
    names = list(subjects)
    every = _row_order(matrix)
    rows = [r for r in every if any(r in subjects[n]["results"] for n in names)]
    not_run = [r for r in every if r not in rows]
    out = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>Binding conformance matrix</title>",
        f"<style>{_STYLE}</style>",
        "</head>",
        "<body>",
        "<h1>Binding conformance matrix</h1>",
        '<p class="lede">One column per harness binding, one row per probe. Each probe drives '
        "the shipped harness with a scripted model and reads what happened from the disk. "
        "Select a cell for its reason, log and evidence.</p>",
        '<div class="scroll"><table>',
        "<thead><tr><th>Probe</th><th>Expected property</th>",
    ]
    for name in names:
        entry = subjects[name]
        tag = " (fixture)" if entry.get("fixture") else ""
        version = escape(str(entry.get("version", "")))
        described = entry.get("description")
        more = f'<span class="tag">{escape(str(described))}</span>' if described else ""
        out.append(
            f'<th class="subject"><a href="#{escape(name)}">{escape(name)}</a>'
            f'<span class="tag">{version}{tag}</span>{more}</th>'
        )
    out.append("</tr></thead>")
    out.append("<tbody>")
    for row in rows:
        expect = escape(str(matrix["probes"].get(row, "")))
        out.append(f"<tr><th><code>{escape(row)}</code></th><td>{expect}</td>")
        for name in names:
            result = subjects[name]["results"].get(row)
            if result is None:
                out.append('<td class="cell none">-</td>')
                continue
            status = str(result["status"])
            out.append(
                f'<td class="cell {_CLASS.get(status, "na")}">'
                f'<a href="#{escape(_anchor(name, row))}">'
                f"{escape(_LABEL.get(status, status))}</a></td>"
            )
        out.append("</tr>")
    out.append("</tbody></table></div>")
    if not_run:
        out.append(
            '<p class="note">Not run for any of these: '
            + ", ".join(f"<code>{escape(r)}</code>" for r in not_run)
            + ".</p>"
        )
    fixtures = [n for n in names if subjects[n].get("fixture")]
    if fixtures:
        out.append(
            '<p class="note">Deliberately broken fixtures (expected to fail some probes): '
            + ", ".join(f"<code>{escape(n)}</code>" for n in fixtures)
            + ".</p>"
        )
    for name in names:
        entry = subjects[name]
        after = "enforced" if entry.get("after_enforced") else "observe-only"
        wire, version = escape(str(entry.get("wire", name))), escape(str(entry.get("version", "")))
        out.append(f'<h2 id="{escape(name)}">{escape(name)}</h2>')
        described = f" {escape(str(entry['description']))}." if entry.get("description") else ""
        out.append(f"<p>Harness <code>{wire}</code> {version}, after point {after}.{described}</p>")
        out.append("<dl>")
        for row in rows:
            result = entry["results"].get(row)
            if result is None:
                continue
            status = str(result["status"])
            out.append(
                f'<dt id="{escape(_anchor(name, row))}"><code>{escape(row)}</code> '
                f'<span class="{_CLASS.get(status, "na")}">{escape(_LABEL.get(status, status))}'
                "</span></dt>"
            )
            out.append(f"<dd>{escape(str(result['reason']))}.")
            if "workspace" in result:
                left_behind = ", ".join(
                    f"<code>{escape(str(f))}</code>" for f in result["workspace"]
                )
                out.append(f"<div>Left in the run's workspace: {left_behind or 'nothing'}.</div>")
            out.append(f'<div class="more">Log: <code>{escape(str(result["log"]))}</code></div>')
            if result.get("reproducer"):
                out.append(
                    '<div class="more">Reproduce: '
                    f"<code>{escape(str(result['reproducer']))}</code></div>"
                )
            if result.get("evidence"):
                evidence = json.dumps(result["evidence"], indent=1, sort_keys=True)
                out.append(
                    f"<details><summary>Evidence</summary><pre>{escape(evidence)}</pre></details>"
                )
            out.append("</dd>")
        out.append("</dl>")
    out += ["</body>", "</html>", ""]
    return "\n".join(out)


def write(matrix: Mapping[str, Any], out: Path) -> tuple[Path, Path]:
    """Write ``matrix.json``, ``matrix.md`` and ``matrix.html``; the first two paths."""
    out.mkdir(parents=True, exist_ok=True)
    as_json, as_md = out / MATRIX_JSON, out / MATRIX_MD
    as_json.write_text(json.dumps(matrix, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    as_md.write_text(markdown(matrix), encoding="utf-8")
    (out / MATRIX_HTML).write_text(html(matrix), encoding="utf-8")
    return as_json, as_md


def normalised(matrix: Mapping[str, Any]) -> dict[str, Any]:
    """The matrix without the fields that differ between identical runs."""
    subjects = {}
    for name, entry in matrix["subjects"].items():
        results = {
            probe: {k: v for k, v in result.items() if k not in VOLATILE}
            for probe, result in entry["results"].items()
        }
        subjects[name] = {**{k: v for k, v in entry.items() if k != "results"}, "results": results}
    return {"probes": dict(matrix["probes"]), "subjects": subjects}


def compare(first: Mapping[str, Any], second: Mapping[str, Any]) -> list[str]:
    """Every difference between two matrices apart from timings, paths and reproducers.

    Each difference is one line. Status and reason differences come first; evidence
    differences (counts the harness may legitimately vary, such as how many model requests
    it sent) are listed after them, marked ``evidence``.
    """
    a, b = normalised(first), normalised(second)
    out: list[str] = []
    evidence: list[str] = []
    if a["probes"] != b["probes"]:
        out.append("the probe lists differ")
    for name in sorted(set(a["subjects"]) | set(b["subjects"])):
        left, right = a["subjects"].get(name), b["subjects"].get(name)
        if left is None or right is None:
            out.append(f"{name}: only in the {'second' if left is None else 'first'} matrix")
            continue
        for key in sorted((set(left) | set(right)) - {"results"}):
            if left.get(key) != right.get(key):
                out.append(f"{name}: {key} {left.get(key)!r} != {right.get(key)!r}")
        for probe in sorted(set(left["results"]) | set(right["results"])):
            x, y = left["results"].get(probe), right["results"].get(probe)
            if x is None or y is None:
                out.append(f"{name}/{probe}: only in one matrix")
                continue
            for key in ("status", "reason"):
                if x.get(key) != y.get(key):
                    out.append(f"{name}/{probe}: {key} {x.get(key)!r} != {y.get(key)!r}")
            if x.get("evidence") != y.get("evidence"):
                evidence.append(
                    f"{name}/{probe}: evidence {x.get('evidence')!r} != {y.get('evidence')!r}"
                )
    return out + evidence


__all__ = [
    "FORMAT",
    "MATRIX_HTML",
    "MATRIX_JSON",
    "MATRIX_MD",
    "compare",
    "empty",
    "html",
    "load",
    "markdown",
    "merge",
    "normalised",
    "write",
]
