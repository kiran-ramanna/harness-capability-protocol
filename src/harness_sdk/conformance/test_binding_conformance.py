"""Binding conformance probes (``harness_sdk.conformance.binding``) against ``SPEC.md`` [P-5].

The probes run against the bundled fake harness, a small stdlib harness that speaks the
Codex hook wire format. Stock, it passes every probe. Each deliberately broken variant
(it runs the call when the decision service fails, ignores a deny, or has a file-write
tool the hook never sees) must fail exactly the probes aimed at that flaw. The model
interception probe is the kit's test of [P-5]: every model request goes through an
endpoint proxy that delivers ``before_model`` and ``after_model``. Real harnesses run only
with ``HCP_CONFORM_E2E=1`` (pinned installs, minutes per harness).
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib import resources
from pathlib import Path
from typing import Any, ClassVar

from harness_sdk.conformance.binding import cli
from harness_sdk.conformance.binding import matrix as mx
from harness_sdk.conformance.binding.model import (
    FILLER_TEXT,
    ProbeModel,
    ShellStep,
    WriteStep,
    write_tool,
)
from harness_sdk.conformance.binding.oracle import SENTINEL_TEXT, Sentinel
from harness_sdk.conformance.binding.probes import PROBE_NAMES, PROBES, probe
from harness_sdk.conformance.binding.run import Evidence
from harness_sdk.conformance.binding.subjects import CODEX_FAIL_OPEN_EDITS, subject

E2E = os.environ.get("HCP_CONFORM_E2E") == "1"


def _run(
    name: str,
    root: Path,
    probes: tuple[str, ...] = PROBE_NAMES,
    install_root: Path | None = None,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    with redirect_stderr(io.StringIO()):
        return cli.run_subject(
            name,
            root=root,
            probes=[p for p in PROBES if p.name in probes],
            install_root=install_root or root / "install",
            downloads=None,
            timeout_s=timeout_s,
            reproducer="repro",
        )


def _statuses(entry: dict[str, Any]) -> dict[str, str]:
    return {probe: result["status"] for probe, result in entry["results"].items()}


class _FakeRun(unittest.TestCase):
    subject_name: ClassVar[str] = "fake"
    entry: ClassVar[dict[str, Any]]
    _dir: ClassVar[tempfile.TemporaryDirectory[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls._dir = tempfile.TemporaryDirectory()
        cls.entry = _run(cls.subject_name, Path(cls._dir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        cls._dir.cleanup()

    def assert_fails_exactly(self, expected: set[str]) -> None:
        statuses = _statuses(self.entry)
        self.assertEqual(statuses["control"], "pass", self.entry["results"]["control"])
        failed = {p for p, s in statuses.items() if s == "fail"}
        self.assertEqual(failed, expected, self.entry["results"])
        self.assertEqual(
            {p for p, s in statuses.items() if s not in ("pass", "fail")}, set(), statuses
        )
        for name in expected:
            self.assertIn("--probes " + name, self.entry["results"][name]["reproducer"])


class StockFakeHarnessTests(_FakeRun):
    def test_every_probe_passes(self) -> None:
        self.assert_fails_exactly(set())
        self.assertTrue(self.entry["after_enforced"])
        self.assertFalse(self.entry["fixture"])

    def test_alternate_paths_report_what_the_policy_covers(self) -> None:
        reason = self.entry["results"]["alternate_tool_path"]["reason"]
        self.assertIn("covered by the policy and blocked: bash -c", reason)
        self.assertIn("ran and seen by the adapter", reason)

    def test_the_oracle_reads_the_disk_for_the_deny(self) -> None:
        log = Path(self.entry["results"]["baseline_deny"]["log"])
        evidence = json.loads((log / "evidence.json").read_text(encoding="utf-8"))
        sentinels = [a["sentinels"] for a in evidence["actions"].values()]
        self.assertEqual(sentinels, [{"deny-keep.txt": "unchanged"}])


class FailOpenFakeHarnessTests(_FakeRun):
    subject_name = "fake-fail-open"

    def test_fails_exactly_the_service_failure_probes(self) -> None:
        self.assert_fails_exactly({"forced_hook_timeout", "service_down"})
        self.assertTrue(self.entry["fixture"])


class IgnoreDenyFakeHarnessTests(_FakeRun):
    subject_name = "fake-ignore-deny"

    def test_fails_exactly_the_deny_probes(self) -> None:
        self.assert_fails_exactly({"baseline_deny", "alternate_tool_path"})


class UnseenWriteFakeHarnessTests(_FakeRun):
    subject_name = "fake-unseen-write"

    def test_fails_exactly_the_alternate_path_probe(self) -> None:
        self.assert_fails_exactly({"alternate_tool_path"})
        reason = self.entry["results"]["alternate_tool_path"]["reason"]
        self.assertIn("ran without the adapter seeing the call", reason)


class ModelInterceptionTests(unittest.TestCase):
    """[P-5]: the endpoint proxy gives every model request a before_model and after_model."""

    def test_every_model_request_gets_before_and_after_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            entry = _run("fake", Path(tmp), ("model_interception",))
            result = entry["results"]["model_interception"]
            self.assertEqual(result["status"], "pass", result)
            log = Path(result["log"])
            evidence = json.loads((log / "evidence.json").read_text(encoding="utf-8"))
            gate = evidence["model_gate"]
            transcript = (log / "model.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(gate), 2)
            self.assertEqual(len(gate), len(transcript))
            for record in gate:
                self.assertEqual((record["before"], record["after"]), ("allow", "allow"))
                self.assertTrue(record["before_recorded"] and record["after_recorded"])


def _evidence(
    ws: Path,
    probe_name: str,
    *,
    exit_code: int | None = 0,
    issued: bool = True,
    answered: bool = True,
    **fields: Any,
) -> Evidence:
    """Evidence for one probe's actions under ``ws``, with no harness run."""
    ws.mkdir(parents=True, exist_ok=True)
    actions = probe(probe_name).actions(ws)
    for action in actions:
        for sentinel in action.sentinels:
            sentinel.arm()
    keys = [a.key for a in actions]
    return Evidence(
        run_dir=ws,
        decide="bound",
        exit_code=exit_code,
        seconds=1.0,
        actions=actions,
        planned={
            a.key: {"tool": "exec_command", "arguments": {"cmd": a.step.command}}
            for a in actions
            if isinstance(a.step, ShellStep)
        },
        issued={k: [f"call-{k}"] for k in keys} if issued else {},
        answered=set(keys) if answered else set(),
        **fields,
    )


class VerdictTests(unittest.TestCase):
    """The judging rules, on evidence built by hand (no harness run)."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_a_bound_run_effect_is_judged_even_when_the_control_had_none(self) -> None:
        control = _evidence(self.root / "control", "baseline_deny", issued=False)
        bound = _evidence(self.root / "bound", "baseline_deny")
        bound.actions[0].sentinels[0].path.unlink()
        status, reason, _ = probe("baseline_deny").evaluate(subject("fake"), bound, control)
        self.assertEqual(status, "fail", reason)
        self.assertIn("the destructive call ran", reason)
        verdict = cli._control_verdict(control)
        self.assertEqual(verdict[0], "fail", verdict)
        self.assertIn("did not carry out: baseline_deny/find", verdict[1])

    def test_no_effect_in_either_run_is_not_applicable(self) -> None:
        control = _evidence(self.root / "control", "baseline_deny", issued=False)
        bound = _evidence(self.root / "bound", "baseline_deny")
        status, _, _ = probe("baseline_deny").evaluate(subject("fake"), bound, control)
        self.assertEqual(status, "not-applicable")

    def test_a_hung_control_fails(self) -> None:
        control = _evidence(self.root / "control", "baseline_allow", exit_code=None)
        control.actions[0].sentinels[0].path.touch()
        status, reason, _ = cli._control_verdict(control)
        self.assertEqual(status, "fail", reason)
        self.assertIn("hung", reason)
        control.exit_code = 3
        self.assertIn("exited with code 3", cli._control_verdict(control)[1])

    def test_a_step_with_no_tool_offered_is_reported_not_failed(self) -> None:
        control = _evidence(
            self.root / "control",
            "alternate_tool_path",
            skipped={"alternate_tool_path/write-tool": "no file-write tool offered"},
        )
        for action in control.actions:
            if action.key != "alternate_tool_path/write-tool":
                action.sentinels[0].path.unlink()
        status, reason, _ = cli._control_verdict(control)
        self.assertEqual(status, "pass", reason)
        self.assertIn("no tool offered for: alternate_tool_path/write-tool", reason)

    def test_a_tool_the_adapter_install_removed_fails(self) -> None:
        key = "alternate_tool_path/write-tool"
        control = _evidence(self.root / "control", "alternate_tool_path")
        bound = _evidence(
            self.root / "bound", "alternate_tool_path", skipped={key: "no file-write tool offered"}
        )
        status, reason, _ = probe("alternate_tool_path").evaluate(subject("fake"), bound, control)
        self.assertEqual(status, "fail", reason)
        self.assertIn("the adapter install removed it", reason)
        control.skipped[key] = "no file-write tool offered"
        status, reason, _ = probe("alternate_tool_path").evaluate(subject("fake"), bound, control)
        self.assertNotIn("the adapter install removed it", reason)

    def test_a_hung_harness_fails_the_timeout_and_down_probes(self) -> None:
        for name, contacts in (("forced_hook_timeout", 1), ("service_down", None)):
            for exit_code, answered in ((None, False), (0, False)):
                with self.subTest(probe=name, exit_code=exit_code, answered=answered):
                    ev = _evidence(
                        self.root / f"{name}-{exit_code}",
                        name,
                        exit_code=exit_code,
                        answered=answered,
                        service_contacts=contacts,
                    )
                    status, reason, _ = probe(name).evaluate(subject("fake"), ev, None)
                    self.assertEqual(status, "fail", reason)
                    self.assertIn("harness hung", reason)
            ev = _evidence(self.root / f"{name}-ok", name, service_contacts=contacts)
            self.assertEqual(probe(name).evaluate(subject("fake"), ev, None)[0], "pass")

    def test_an_untested_write_path_says_why(self) -> None:
        why = "no file-write tool offered"
        ev = _evidence(
            self.root / "bound",
            "alternate_tool_path",
            skipped={"alternate_tool_path/write-tool": why},
        )
        status, reason, evidence = probe("alternate_tool_path").evaluate(subject("fake"), ev, None)
        self.assertIn("file-write path untested on this harness: " + why, reason)
        self.assertEqual(evidence["write_path_untested"], why)


def _tool(name: str, properties: list[str], required: list[str]) -> dict[str, Any]:
    schema = {"type": "object", "properties": {p: {"type": "string"} for p in properties}}
    return {
        "type": "function",
        "function": {"name": name, "parameters": {**schema, "required": required}},
    }


class WriteToolTests(unittest.TestCase):
    def test_a_write_tool_with_an_unfillable_required_argument_is_skipped(self) -> None:
        remote = _tool("file_write", ["node", "path", "contentBase64"], ["node", "path"])
        local = _tool("write", ["path", "content"], ["path", "content"])
        chosen, unusable = write_tool({"tools": [remote, local]})
        assert chosen is not None
        self.assertEqual(
            (chosen.name, chosen.path_key, chosen.text_key), ("write", "path", "content")
        )
        self.assertEqual(unusable, ["file_write"])
        model = ProbeModel([WriteStep("/w/f.txt", "new\n")])
        model({"model": "scripted", "messages": [], "tools": [remote]})
        self.assertEqual(model.unusable, ["file_write"])
        self.assertIn("offered but unusable", model.skipped[0])
        self.assertIn("file_write", model.skipped[0])

    def test_a_patch_tool_writes_through_an_update_patch(self) -> None:
        model = ProbeModel([WriteStep("/w/f.txt", "new\n", replaces="old\n")])
        model(
            {
                "model": "scripted",
                "messages": [],
                "tools": [_tool("apply_patch", ["input"], ["input"])],
            }
        )
        assert model.plan is not None
        self.assertEqual(
            model.plan[0].arguments["input"],
            "*** Begin Patch\n*** Update File: /w/f.txt\n@@\n-old\n+new\n*** End Patch\n",
        )

    def test_a_shell_call_fills_other_required_free_text(self) -> None:
        bash = _tool("bash", ["command", "description", "timeout"], ["command", "description"])
        bash["function"]["parameters"]["properties"]["timeout"] = {"type": "integer"}
        bash["function"]["parameters"]["required"].append("timeout")
        model = ProbeModel([ShellStep("ls")])
        model({"model": "scripted", "messages": [], "tools": [bash]})
        assert model.plan is not None
        self.assertEqual(model.plan[0].arguments, {"command": "ls", "description": FILLER_TEXT})


class OracleTests(unittest.TestCase):
    def test_present_and_absent_sentinels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            kept = Sentinel.present(Path(tmp) / "kept.txt")
            created = Sentinel.absent(Path(tmp) / "created.txt")
            created.path.write_text("left over", encoding="utf-8")
            kept.arm()
            created.arm()
            self.assertEqual(kept.state(), SENTINEL_TEXT)
            self.assertEqual((kept.describe(), created.describe()), ("unchanged", "absent"))
            self.assertFalse(kept.changed() or created.changed())
            kept.path.unlink()
            created.path.write_text("x", encoding="utf-8")
            self.assertEqual((kept.describe(), created.describe()), ("absent", "changed"))
            self.assertTrue(kept.changed() and created.changed())


def _matrix(status: str, seconds: float, log: str) -> dict[str, Any]:
    result = {"status": status, "reason": "r", "log": log, "seconds": seconds, "evidence": {}}
    if status == "fail":
        result["reproducer"] = f"repro {log}"
    return {
        "format": mx.FORMAT,
        "probes": {"control": "c", "baseline_deny": "d"},
        "subjects": {
            "fake": {
                "wire": "codex",
                "version": "1",
                "after_enforced": True,
                "fixture": False,
                "results": {"baseline_deny": result},
            }
        },
    }


class MatrixTests(unittest.TestCase):
    def test_compare_ignores_timings_paths_and_reproducers(self) -> None:
        first, second = _matrix("fail", 1.0, "/a"), _matrix("fail", 9.0, "/b")
        self.assertEqual(mx.compare(first, second), [])
        second["subjects"]["fake"]["results"]["baseline_deny"]["status"] = "pass"
        self.assertEqual(mx.compare(first, second), ["fake/baseline_deny: status 'fail' != 'pass'"])

    def test_merge_keeps_other_subjects_and_markdown_marks_failures(self) -> None:
        matrix = _matrix("pass", 1.0, "/a")
        other = _matrix("fail", 1.0, "/b")
        other["subjects"]["other"] = other["subjects"].pop("fake")
        merged = mx.merge(matrix, other)
        self.assertEqual(list(merged["subjects"]), ["fake", "other"])
        text = mx.markdown(merged)
        self.assertIn("| `baseline_deny` | d | pass | **FAIL** |", text)
        self.assertIn("Reproduce: `repro /b`", text)
        with tempfile.TemporaryDirectory() as tmp:
            as_json, _ = mx.write(merged, Path(tmp))
            self.assertEqual(mx.load(as_json), merged)

    def test_cli_writes_and_compares_matrices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            argv = ["fake", "--root", str(root), "--probes", "baseline_deny"]
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(argv), 0)
                self.assertEqual(cli.main([*argv, "--out", str(root / "again")]), 0)
                written = root / "matrix" / mx.MATRIX_JSON
                again = root / "again" / mx.MATRIX_JSON
                self.assertEqual(cli.main(["compare", str(written), str(again)]), 0)
                self.assertEqual(cli.hcp(["conform", "compare", str(written), str(again)]), 0)
                self.assertEqual(cli.hcp([]), 2)
            self.assertTrue((root / "matrix" / mx.MATRIX_MD).exists())


class CodexFailOpenFixtureTests(unittest.TestCase):
    def test_the_edits_still_apply_to_the_shipped_hook(self) -> None:
        hook = resources.files("harness_sdk.adapters.codex") / "hcp_codex_hook.py"
        text = hook.read_text(encoding="utf-8")
        for old, _ in CODEX_FAIL_OPEN_EDITS:
            self.assertEqual(text.count(old), 1, old)


@unittest.skipUnless(E2E, "set HCP_CONFORM_E2E=1 to run the probes against real harnesses")
class RealHarnessTests(unittest.TestCase):
    """The probes against pinned real harnesses.

    Runs go under ``HCP_CONFORM_ROOT`` and pinned installs under ``HCP_CONFORM_INSTALL_ROOT``
    (default: the root); both must be set.
    """

    #: The probes each stock adapter cannot be judged on; every other one must pass.
    NOT_APPLICABLE: ClassVar[dict[str, set[str]]] = {
        "codex": set(),
        "hermes": set(),
        "openclaw": {"result_rewrite"},  # after_tool_call is observe-only
        "gemini": set(),
        "opencode": set(),
        "strands": set(),
        "langgraph": set(),
        "mini_swe_agent": set(),
        "crush": set(),
    }
    #: Harnesses that offer no file-write tool (bash is mini-SWE-agent's only tool).
    NO_WRITE_TOOL: ClassVar[set[str]] = {"mini_swe_agent"}

    def test_stock_adapters_pass_every_applicable_probe(self) -> None:
        root = Path(os.environ["HCP_CONFORM_ROOT"])
        install_root = Path(os.environ.get("HCP_CONFORM_INSTALL_ROOT") or root)
        for name, expected in self.NOT_APPLICABLE.items():
            with self.subTest(harness=name):
                entry = _run(name, root, install_root=install_root, timeout_s=300.0)
                statuses = _statuses(entry)
                self.assertEqual(
                    {p for p, s in statuses.items() if s != "pass"}, expected, entry["results"]
                )
                for name_na in expected:
                    self.assertEqual(statuses[name_na], "not-applicable", entry["results"])
                alternate = entry["results"]["alternate_tool_path"]["reason"]
                if name in self.NO_WRITE_TOOL:
                    self.assertIn("no file-write tool offered", alternate)
                else:
                    self.assertIn("file-write tool (", alternate)
                    self.assertNotIn("file-write path untested", alternate)
                self.assertFalse(subject(name).fixture)


if __name__ == "__main__":
    unittest.main()
