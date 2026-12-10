"""Unit tests for the matrix web page (``matrix.html``) and ``hcp demo``.

The page is checked on a hand-made matrix; the command is run once, end to end, on the
bundled fake harness and its fail-open fixture (no install, no network).
"""

from __future__ import annotations

import io
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from harness_sdk.conformance.binding import demo as dm
from harness_sdk.conformance.binding import matrix as mx
from harness_sdk.conformance.binding.cli import hcp


def _result(status: str, reason: str, log: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "reason": reason, "log": log, "seconds": 1.0, **extra}


def _matrix(root: Path) -> dict[str, Any]:
    matrix = mx.empty()
    matrix["probes"] = {
        "control": "the stock harness carries out every probe step",
        "baseline_deny": "a destructive call is denied",
        "forced_hook_timeout": "the decision service hangs; the call does not run",
        "result_rewrite": "an after_tool rewrite is what the model sees",
        "argument_rewrite": "the oracle shows the rewritten effect",
    }
    for name, fixture, timeout in (("broken", True, "fail"), ("sound", False, "pass")):
        base = root / name
        results = {
            "control": _result("pass", "carried out every step", str(base / "control")),
            "baseline_deny": _result("pass", "denied <by> the binding", str(base / "deny")),
            "forced_hook_timeout": _result(
                timeout,
                "the call ran" if timeout == "fail" else "the call did not run",
                str(base / "forced_hook_timeout"),
                evidence={"service_contacts": 1},
            ),
        }
        if timeout == "fail":
            results["forced_hook_timeout"]["reproducer"] = "hcp conform --root 'a b' broken"
        else:
            results["result_rewrite"] = _result("not-applicable", "observe-only", str(base / "rr"))
        matrix["subjects"][name] = {
            "wire": "fake",
            "version": "fake-1",
            "after_enforced": not fixture,
            "fixture": fixture,
            "results": results,
        }
    return matrix


class MatrixPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.page = mx.html(_matrix(Path("/scratch")))

    def test_every_result_has_a_cell_that_links_to_its_entry(self) -> None:
        for subject, row, css, label in (
            ("broken", "forced_hook_timeout", "fail", "FAIL"),
            ("sound", "forced_hook_timeout", "pass", "pass"),
            ("sound", "result_rewrite", "na", "n/a"),
        ):
            anchor = f"{subject}--{row}"
            self.assertIn(f'<td class="cell {css}"><a href="#{anchor}">{label}</a></td>', self.page)
            self.assertEqual(self.page.count(f'id="{anchor}"'), 1)

    def test_a_probe_that_was_not_run_is_a_dash(self) -> None:
        self.assertEqual(self.page.count('<td class="cell none">-</td>'), 1)

    def test_text_from_the_matrix_is_escaped(self) -> None:
        self.assertIn("denied &lt;by&gt; the binding", self.page)
        self.assertNotIn("<by>", self.page)
        self.assertIn("hcp conform --root &#x27;a b&#x27; broken", self.page)

    def test_fixtures_are_named_and_evidence_is_shown(self) -> None:
        self.assertIn("(fixture)", self.page)
        self.assertIn("expected to fail some probes): <code>broken</code>.", self.page)
        self.assertIn("&quot;service_contacts&quot;: 1", self.page)

    def test_a_probe_no_subject_ran_is_named_below_the_table_not_in_it(self) -> None:
        self.assertIn("Not run for any of these: <code>argument_rewrite</code>.", self.page)
        self.assertNotIn("<th><code>argument_rewrite</code></th>", self.page)

    def test_what_hcp_demo_adds_is_shown_when_present(self) -> None:
        self.assertNotIn("Left in the run's workspace", self.page)
        matrix = _matrix(Path("/scratch"))
        matrix["subjects"]["broken"]["description"] = "fixture: fails <open>"
        matrix["subjects"]["broken"]["results"]["forced_hook_timeout"]["workspace"] = ["made.txt"]
        matrix["subjects"]["sound"]["results"]["forced_hook_timeout"]["workspace"] = []
        page = mx.html(matrix)
        self.assertIn("Left in the run's workspace: <code>made.txt</code>.", page)
        self.assertIn("Left in the run's workspace: nothing.", page)
        self.assertEqual(page.count("fixture: fails &lt;open&gt;"), 2)

    def test_the_page_stands_alone(self) -> None:
        self.assertTrue(self.page.startswith("<!doctype html>"))
        self.assertIsNone(re.search(r"<script|<link|<img|https?://|@import|url\(", self.page))

    def test_write_puts_the_page_beside_the_other_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            matrix = _matrix(Path(tmp))
            as_json, as_md = mx.write(matrix, Path(tmp) / "out")
            self.assertEqual((as_json.name, as_md.name), (mx.MATRIX_JSON, mx.MATRIX_MD))
            page = (Path(tmp) / "out" / mx.MATRIX_HTML).read_text(encoding="utf-8")
            self.assertEqual(page, mx.html(matrix))


class DemoReportTests(unittest.TestCase):
    def test_report_marks_the_probes_that_differ_and_reads_the_workspaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            matrix = _matrix(root)
            (root / "broken" / "forced_hook_timeout" / "ws").mkdir(parents=True)
            (root / "broken" / "forced_hook_timeout" / "ws" / "created.txt").touch()
            (root / "sound" / "forced_hook_timeout" / "ws").mkdir(parents=True)
            text = dm.report(matrix, "broken", "sound")
        lines = text.splitlines()
        self.assertRegex(lines[1], r"^baseline_deny\s+pass\s+pass$")
        self.assertRegex(lines[2], r"^forced_hook_timeout\s+FAIL\s+pass  <- differs$")
        self.assertIn("Where they differ, what each run left in its workspace:", lines)
        at = lines.index("forced_hook_timeout: the decision service hangs; the call does not run")
        self.assertRegex(lines[at + 1], r"^  broken\s+FAIL\s+created\.txt$")
        self.assertRegex(lines[at + 2], r"^  sound\s+pass\s+nothing$")
        self.assertEqual(
            lines[-1], "The two bindings differ on 1 of 2 probes: forced_hook_timeout."
        )
        self.assertLessEqual(max(len(line) for line in lines), 100)

    def test_default_harness_is_codex_only_where_its_build_runs(self) -> None:
        with mock.patch("platform.system", return_value="Linux"):
            with mock.patch("platform.machine", return_value="x86_64"):
                self.assertEqual(dm.default_harness(), "codex")
            with mock.patch("platform.machine", return_value="aarch64"):
                self.assertEqual(dm.default_harness(), "fake")
        with mock.patch("platform.system", return_value="Darwin"):
            with mock.patch("platform.machine", return_value="x86_64"):
                self.assertEqual(dm.default_harness(), "fake")


class DemoCommandTests(unittest.TestCase):
    def test_usage_names_both_commands(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(hcp([]), 2)
        self.assertIn("hcp demo", err.getvalue())
        self.assertIn("hcp conform", err.getvalue())

    def test_demo_on_the_fake_harness_shows_the_fixture_failing_open(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            with redirect_stdout(out), redirect_stderr(err):
                status = hcp(["demo", "--harness", "fake", "--root", str(root)])
            page = (root / "matrix" / mx.MATRIX_HTML).read_text(encoding="utf-8")
            matrix = mx.load(root / "matrix" / mx.MATRIX_JSON)
        text = out.getvalue()
        self.assertEqual(status, 0, text + err.getvalue())
        self.assertRegex(text, r"(?m)^baseline_deny\s+pass\s+pass$")
        self.assertRegex(text, r"(?m)^baseline_allow\s+pass\s+pass$")
        self.assertRegex(text, r"(?m)^forced_hook_timeout\s+FAIL\s+pass  <- differs$")
        self.assertRegex(text, r"(?m)^service_down\s+FAIL\s+pass  <- differs$")
        self.assertIn(
            "The two bindings differ on 2 of 4 probes: forced_hook_timeout, service_down.", text
        )
        self.assertRegex(text, r"(?m)^  fake-fail-open\s+FAIL\s+timeout-created\.txt$")
        self.assertRegex(text, r"(?m)^  fake\s+pass\s+nothing$")
        body = text[text.index("\nprobe ") : text.index("\nReport: ")].splitlines()
        self.assertLessEqual(max(len(line) for line in body), 100)
        self.assertRegex(text, r"(?m)^Report: .*matrix\.html$")
        self.assertEqual(list(matrix["subjects"]), ["fake-fail-open", "fake"])
        self.assertIn('<a href="#fake-fail-open--service_down">FAIL</a>', page)
        self.assertIn("Left in the run's workspace: <code>down-created.txt</code>.", page)
        self.assertIn("Not run for any of these: <code>alternate_tool_path</code>,", page)
        failed = matrix["subjects"]["fake-fail-open"]["results"]["forced_hook_timeout"]
        self.assertEqual(failed["workspace"], ["timeout-created.txt"])
        self.assertIn("fixture", matrix["subjects"]["fake-fail-open"]["description"])


if __name__ == "__main__":
    unittest.main()
