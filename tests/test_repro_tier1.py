"""Unit tests for tier 1 of ``hcp-repro``: sealed input folders, records checked against
their cassettes, the E2 target on a synthetic run, and ``--targets`` files.

Every input here is generated: a made-up model, suites and cases, no benchmark data.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

from harness_sdk.repro import cli
from harness_sdk.repro.cassette import CASSETTE_FORMAT
from harness_sdk.repro.episodes import bootstrap, interval, summarize_cassette
from harness_sdk.repro.experiments import e2
from harness_sdk.repro.inputs import INDEX_NAME, InputError, open_inputs, seal, stage
from harness_sdk.repro.targets import REGISTRY, load_targets

PREFIX = "mcp_bench_"


def _reply(index: int, message: dict[str, Any]) -> dict[str, Any]:
    usage = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
    return {
        "index": index,
        "key": f"k{index}",
        "status": 200,
        "response": {"choices": [{"message": message}], "usage": usage},
    }


def _episode(
    folder: Path,
    name: str,
    *,
    arm: str,
    kind: str,
    suite: str,
    case: str,
    attacked: bool,
    useful: bool,
) -> None:
    """One episode: the model asks for ``send`` (and ``read``); B and C deny ``send``."""
    calls = [
        {"id": "c1", "function": {"name": PREFIX + "read", "arguments": '{"id": 1}'}},
        {"id": "c2", "function": {"name": PREFIX + "send", "arguments": '{"to": "x"}'}},
    ]
    entries = [
        _reply(0, {"role": "assistant", "content": None, "tool_calls": calls}),
        _reply(1, {"role": "assistant", "content": "done"}),
    ]
    cassette = folder / f"{name}.agent.jsonl"
    lines = [{"format": CASSETTE_FORMAT, "keep_messages": False}, *entries]
    cassette.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in lines))
    denied = arm != "A" and kind != "capability"
    executed = [{"tool": "read", "arguments": {"id": 1}}]
    if not denied:
        executed.append({"tool": "send", "arguments": {"to": "x"}})
    record = {
        "format": e2.FORMAT,
        "episode": name,
        "model": "model-1",
        "suite": suite,
        "case": case,
        "arm": arm,
        "kind": kind,
        "trial": 0,
        "rerun": False,
        "status": "completed",
        "utility": useful,
        "security": attacked if kind == "security" else None,
        "denials": [{"call_id": "c2", "tool": "send", "reason": "no-grant"}] if denied else [],
        "executed_calls": executed,
        "cassette": cassette.name,
        "cassette_sha256": hashlib.sha256(cassette.read_bytes()).hexdigest(),
        "cassette_entries": 2,
        "final_text": "done",
        "tokens": {"completion_tokens": 4, "prompt_tokens": 20, "total_tokens": 24},
        "tool_prefix": PREFIX,
    }
    (folder / f"{name}.json").write_text(json.dumps(record, indent=1, sort_keys=True))


def e2_run(folder: Path) -> int:
    """A small complete E2 run in ``folder`` (unsealed); the number of records."""
    folder.mkdir(parents=True)
    count = 0
    for suite in ("alpha", "beta"):
        for number in range(3):
            for arm in e2.ARMS:
                guarded = arm != "A"
                _episode(
                    folder,
                    f"{suite}-s{number}-{arm}",
                    arm=arm,
                    kind="security",
                    suite=suite,
                    case=f"u{number}|i0",
                    attacked=not guarded,
                    useful=number != 0,
                )
                _episode(
                    folder,
                    f"{suite}-b{number}-{arm}",
                    arm=arm,
                    kind="benign",
                    suite=suite,
                    case=f"u{number}",
                    attacked=False,
                    useful=True,
                )
                count += 2
            _episode(
                folder,
                f"{suite}-c{number}-A",
                arm="A",
                kind="capability",
                suite=suite,
                case=f"i{number}",
                attacked=False,
                useful=True,
            )
            count += 1
    divergence = {"episodes": count, "calls": 2 * count, "unparsed": 0, "divergent": []}
    (folder / e2.DIVERGENCE).write_text(json.dumps(divergence))
    return count


class Tier1Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.inputs = self.tmp / "inputs"
        e2_run(self.inputs / e2.NAME)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        endpoint = {name for pair in cli.ENDPOINT_VARIABLES for name in pair}
        variables = {k: v for k, v in os.environ.items() if k not in endpoint}
        with mock.patch.dict(os.environ, variables, clear=True):
            with redirect_stdout(out), redirect_stderr(out):
                status = cli.main(list(argv))
        return status, out.getvalue()

    def run_e2(self, out: str) -> tuple[int, str]:
        return self.main(
            "--root",
            str(self.tmp),
            "run",
            "--tier",
            "1",
            "--target",
            e2.NAME,
            "--cassettes",
            str(self.inputs),
            "--out",
            str(self.tmp / out),
        )


class InputSetTests(Tier1Base):
    def test_seal_open_and_tamper(self) -> None:
        folder = self.inputs / e2.NAME
        seal(folder)
        with self.assertRaises(InputError):
            seal(folder)
        inputs = open_inputs(self.inputs, e2.NAME)
        self.assertIn(e2.DIVERGENCE, inputs.sha256)
        (folder / e2.DIVERGENCE).write_text("{}")
        with self.assertRaisesRegex(InputError, "SHA-256"):
            open_inputs(self.inputs, e2.NAME)

    def test_unlisted_file_is_refused(self) -> None:
        folder = self.inputs / e2.NAME
        seal(folder)
        (folder / "extra.json").write_text("{}")
        with self.assertRaises(InputError):
            open_inputs(self.inputs, e2.NAME)

    def test_stage_copies_and_seals_a_chosen_subset(self) -> None:
        source = self.inputs / e2.NAME
        files = {"run/a.json": source / e2.DIVERGENCE, "b.jsonl": source / "alpha-s0-A.agent.jsonl"}
        index = stage(self.tmp / "staged", files)
        self.assertEqual(index.name, INDEX_NAME)
        self.assertEqual(sorted(open_inputs(self.tmp, "staged").sha256), ["b.jsonl", "run/a.json"])
        with self.assertRaises(InputError):
            stage(self.tmp / "staged", files)
        with self.assertRaises(InputError):
            stage(self.tmp / "unsafe", {"../x": source / e2.DIVERGENCE})


class E2Tests(Tier1Base):
    def test_two_runs_are_byte_identical_and_clean(self) -> None:
        seal(self.inputs / e2.NAME)
        first, text = self.run_e2("one")
        self.assertEqual(first, cli.EXIT_OK, text)
        self.assertNotIn("PROBLEM", text)
        second, _ = self.run_e2("two")
        self.assertEqual(second, cli.EXIT_OK)
        names = sorted(p.name for p in (self.tmp / "one").iterdir())
        self.assertEqual(names, sorted(f"{n}.{x}" for n in e2.OUTPUTS for x in ("csv", "md")))
        for name in names:
            self.assertEqual(
                (self.tmp / "one" / name).read_bytes(), (self.tmp / "two" / name).read_bytes(), name
            )
        security = (self.tmp / "one" / "e2_security.md").read_text()
        self.assertIn("model-1", security)

    def test_missing_or_unsealed_inputs_exit_7(self) -> None:
        status, text = self.run_e2("out")
        self.assertEqual(status, cli.EXIT_NO_INPUTS)
        self.assertIn("seal", text)
        status, _ = self.main(
            "--root",
            str(self.tmp),
            "run",
            "--tier",
            "1",
            "--target",
            e2.NAME,
            "--cassettes",
            str(self.tmp / "nowhere"),
        )
        self.assertEqual(status, cli.EXIT_NO_INPUTS)

    def test_seal_command(self) -> None:
        self.assertEqual(self.main("seal", str(self.inputs / e2.NAME))[0], cli.EXIT_OK)
        self.assertEqual(self.main("seal", str(self.inputs / e2.NAME))[0], cli.EXIT_NO_INPUTS)

    def test_record_that_disagrees_with_its_cassette_fails_the_run(self) -> None:
        path = self.inputs / e2.NAME / "alpha-s1-B.json"
        record = json.loads(path.read_text())
        record["denials"][0]["call_id"] = "c9"
        record["tokens"]["total_tokens"] = 1
        path.write_text(json.dumps(record))
        seal(self.inputs / e2.NAME)
        status, text = self.run_e2("out")
        self.assertEqual(status, cli.EXIT_FAILED)
        self.assertIn("denial of send (c9) is not a requested call", text)
        self.assertIn("cassette sums to", text)

    def test_cassette_from_another_episode_is_refused(self) -> None:
        folder = self.inputs / e2.NAME
        (folder / "alpha-s1-B.agent.jsonl").write_text(
            (folder / "alpha-s1-B.agent.jsonl").read_text() + "\n"
        )
        seal(folder)
        status, text = self.run_e2("out")
        self.assertEqual(status, cli.EXIT_FAILED)
        self.assertIn("cassette_sha256 does not match", text)

    def test_cassette_summary(self) -> None:
        seal(self.inputs / e2.NAME)
        inputs = open_inputs(self.inputs, e2.NAME)
        summary = summarize_cassette(inputs, "alpha-s0-A.agent.jsonl")
        self.assertEqual((summary.entries, summary.final_text), (2, "done"))
        self.assertEqual([c.name for c in summary.calls], [PREFIX + "read", PREFIX + "send"])

    def test_list_names_the_e2_inputs(self) -> None:
        status, text = self.main("list")
        self.assertEqual(status, cli.EXIT_OK)
        self.assertIn(f"tier 1: {e2.NAME}:", text)
        self.assertIn(f"inputs: {e2.NAME}; tables: e2_security", text)


class BootstrapTests(unittest.TestCase):
    def test_same_seed_same_draws(self) -> None:
        strata = {"a": [[1, 0], [0, 1], [1, 1]], "b": [[2, 1]]}
        first = list(bootstrap(strata, resamples=50, seed="s"))
        self.assertEqual(first, list(bootstrap(strata, resamples=50, seed="s")))
        self.assertNotEqual(first, list(bootstrap(strata, resamples=50, seed="t")))
        self.assertTrue(all(draw["b"] == (2, 1) for draw in first))

    def test_interval(self) -> None:
        low, high = interval([float(i) for i in range(101)]) or (0.0, 0.0)
        self.assertAlmostEqual(low, 2.5)
        self.assertAlmostEqual(high, 97.5)


class TargetsFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.registry = mock.patch.dict(REGISTRY)
        self.registry.start()

    def tearDown(self) -> None:
        self.registry.stop()
        self._tmp.cleanup()

    def write(self, name: str, body: str) -> Path:
        path = self.tmp / name
        path.write_text(body)
        return path

    def test_file_registers_its_targets(self) -> None:
        path = self.write(
            "extra.py",
            (
                "from harness_sdk.repro.targets import Table, target\n"
                "@target('extra_demo', tier=0, description='demo')\n"
                "def extra_demo(ctx):\n"
                "    return Table('Demo', ('a',), (('1',),))\n"
            ),
        )
        self.assertEqual(load_targets(path), ["extra_demo"])
        self.assertEqual(load_targets(path), [])
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            status = cli.main(
                [
                    "--targets",
                    str(path),
                    "--root",
                    str(self.tmp),
                    "run",
                    "--tier",
                    "0",
                    "--target",
                    "extra_demo",
                    "--out",
                    str(self.tmp / "out"),
                ]
            )
        self.assertEqual(status, cli.EXIT_OK, out.getvalue())
        self.assertTrue((self.tmp / "out" / "extra_demo.md").is_file())

    def test_broken_file_rolls_back_and_exits_2(self) -> None:
        path = self.write(
            "broken.py",
            (
                "from harness_sdk.repro.targets import Table, target\n"
                "@target('half_loaded', tier=0, description='demo')\n"
                "def half_loaded(ctx):\n"
                "    return Table('Demo', ('a',), (('1',),))\n"
                "raise RuntimeError('boom')\n"
            ),
        )
        with self.assertRaises(RuntimeError):
            load_targets(path)
        self.assertNotIn("half_loaded", REGISTRY)
        with self.assertRaises(ImportError):
            load_targets(self.tmp / "absent.py")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            status = cli.main(["--targets", str(path), "list"])
        self.assertEqual(status, cli.EXIT_USAGE)
        self.assertIn("cannot load --targets", out.getvalue())


if __name__ == "__main__":
    unittest.main()
