"""Unit tests for the proof package (``harness_sdk.repro``) and ``hcp-repro``.

Dataset fetching against local archives (``file://`` and a loopback HTTP server, never
the network), cassette recording and replay through the wire shim, the target registry
and the command's exit codes.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import http.client
import io
import json
import os
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from harness_sdk.adapters.scripted import ScriptedModel
from harness_sdk.adapters.shim import WireShim
from harness_sdk.repro import cli
from harness_sdk.repro import fetch as fx
from harness_sdk.repro.cassette import (
    REDACTED,
    Recorder,
    Replay,
    entry_for,
    read_cassette,
    redact,
    request_key,
)
from harness_sdk.repro.targets import Context, Table, Target, run_tier, target

REPO = Path(__file__).resolve().parents[1]
TIMING = frozenset({"started_at", "elapsed_ms"})
SHELL_TOOL = {
    "type": "function",
    "function": {
        "name": "shell",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
    },
}


def _tarball(path: Path, files: dict[str, bytes], links: dict[str, str] | None = None) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target_name in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target_name
            tar.addfile(info)


def _ordered_tarball(entries: list[tuple[str, bytes, str]]) -> bytes:
    """A gzipped tar of ``(name, type, linkname)`` entries, in order; files hold b"x" and
    hard links get mode 0o777."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, kind, linkname in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.linkname = linkname
            modes = {tarfile.DIRTYPE: 0o755, tarfile.LNKTYPE: 0o777}
            info.mode = modes.get(kind, 0o644)
            data = b"x" if kind == tarfile.REGTYPE else b""
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@contextlib.contextmanager
def _without_data_filter() -> Iterator[None]:
    """Hide ``tarfile.data_filter``, as on Python 3.11 before 3.11.4."""
    saved = tarfile.data_filter
    delattr(tarfile, "data_filter")
    try:
        yield
    finally:
        tarfile.data_filter = saved


def _pin(archive: Path, url: str, **changes: Any) -> fx.Dataset:
    data = archive.read_bytes()
    fields: dict[str, Any] = {
        "name": "demo",
        "version": "1.0",
        "url": url,
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "filename": "demo-1.0.tar.gz",
        "licence": "MIT",
        "source": "test archive",
        "use": "tests",
    }
    fields.update(changes)
    return fx.Dataset(**fields)


def _manifest(path: Path, *datasets: fx.Dataset) -> Path:
    entries = [{f: getattr(d, f) for f in fx.FIELDS} for d in datasets]
    path.write_text(json.dumps({"format": fx.MANIFEST_FORMAT, "datasets": entries}))
    return path


def _post(url: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(
        url + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


class ManifestTests(unittest.TestCase):
    def test_shipped_manifest_pins_both_datasets(self) -> None:
        datasets = fx.load_manifest(REPO / "repro" / "datasets.json")
        self.assertEqual([d.name for d in datasets], ["agentdojo", "tau2-bench"])
        for dataset in datasets:
            self.assertTrue(dataset.url.startswith("https://"), dataset.url)
            self.assertRegex(dataset.sha256, r"^[0-9a-f]{64}$")
            self.assertGreater(dataset.size, 0)
            self.assertEqual(dataset.licence, "MIT")

    def test_malformed_manifests_are_refused(self) -> None:
        good = {f: "x" for f in fx.FIELDS} | {
            "name": "demo",
            "url": "https://example.org/demo.tar.gz",
            "sha256": "a" * 64,
            "size": 1,
            "filename": "demo.tar.gz",
        }
        cases = {
            "wrong format": {"format": "other", "datasets": [good]},
            "short sha": {"format": fx.MANIFEST_FORMAT, "datasets": [good | {"sha256": "ab"}]},
            "path filename": {
                "format": fx.MANIFEST_FORMAT,
                "datasets": [good | {"filename": "../demo.tar.gz"}],
            },
            "zip": {"format": fx.MANIFEST_FORMAT, "datasets": [good | {"filename": "d.zip"}]},
            "scheme": {"format": fx.MANIFEST_FORMAT, "datasets": [good | {"url": "ftp://x/y"}]},
            "extra field": {"format": fx.MANIFEST_FORMAT, "datasets": [good | {"extra": 1}]},
            "repeated name": {"format": fx.MANIFEST_FORMAT, "datasets": [good, good]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "datasets.json"
            path.write_text(json.dumps({"format": fx.MANIFEST_FORMAT, "datasets": [good]}))
            self.assertEqual(len(fx.load_manifest(path)), 1)
            for label, data in cases.items():
                with self.subTest(label):
                    path.write_text(json.dumps(data))
                    with self.assertRaises(fx.FetchError):
                        fx.load_manifest(path)

    def test_select_refuses_unknown_names(self) -> None:
        datasets = fx.load_manifest(REPO / "repro" / "datasets.json")
        self.assertEqual([d.name for d in fx.select(datasets, ["tau2-bench"])], ["tau2-bench"])
        with self.assertRaises(fx.FetchError):
            fx.select(datasets, ["nope"])


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.archive = self.tmp / "demo-1.0.tar.gz"
        _tarball(self.archive, {"demo-1.0/data.txt": b"hello\n"})
        self.cache = self.tmp / "cache"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fetch_checks_unpacks_and_then_reuses(self) -> None:
        dataset = _pin(self.archive, self.archive.as_uri())
        first = fx.fetch(dataset, self.cache)
        self.assertTrue(first.downloaded and first.unpacked)
        assert first.extracted is not None
        self.assertEqual((first.extracted / "demo-1.0" / "data.txt").read_text(), "hello\n")
        second = fx.fetch(dataset, self.cache)
        self.assertFalse(second.downloaded or second.unpacked)
        self.assertEqual(
            sorted(p.name for p in (self.cache / "demo").iterdir()), ["demo-1.0.tar.gz", "src"]
        )

    def test_fetch_over_http(self) -> None:
        handler = functools.partial(_QuietHandler, directory=str(self.tmp))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/{self.archive.name}"
            result = fx.fetch(_pin(self.archive, url), self.cache, extract=False)
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(result.downloaded)
        self.assertIsNone(result.extracted)
        self.assertEqual(result.archive.read_bytes(), self.archive.read_bytes())

    def test_mismatching_download_is_refused_and_not_kept(self) -> None:
        for label, change in (("sha", {"sha256": "0" * 64}), ("size", {"size": 10})):
            with self.subTest(label):
                dataset = _pin(self.archive, self.archive.as_uri(), **change)
                with self.assertRaises(fx.ChecksumMismatch):
                    fx.fetch(dataset, self.cache)
                self.assertEqual(list((self.cache / "demo").iterdir()), [])

    def test_mismatching_cached_file_is_refused_and_left_alone(self) -> None:
        dataset = _pin(self.archive, self.archive.as_uri())
        cached = self.cache / "demo" / dataset.filename
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"tampered")
        with self.assertRaises(fx.ChecksumMismatch):
            fx.fetch(dataset, self.cache)
        self.assertEqual(cached.read_bytes(), b"tampered")
        self.assertFalse((self.cache / "demo" / "src").exists())

    def test_unsafe_members_are_refused(self) -> None:
        cases: dict[str, tuple[dict[str, bytes], dict[str, str]]] = {
            "parent path": ({"../evil.txt": b"x"}, {}),
            "absolute path": ({"/evil.txt": b"x"}, {}),
            "link out": ({}, {"top/link": "../../outside"}),
            "absolute link": ({}, {"top/link": "/etc/passwd"}),
        }
        for label, (files, links) in cases.items():
            with self.subTest(label):
                bad = self.tmp / "bad.tar.gz"
                _tarball(bad, files, links)
                dest = self.tmp / "out" / "src"
                with self.assertRaises(fx.FetchError):
                    fx.unpack(bad, dest, "sha")
                self.assertFalse(dest.exists())
                self.assertFalse((self.tmp / "evil.txt").exists())

    def test_members_reaching_out_through_earlier_links_are_refused(self) -> None:
        file, sym, folder = tarfile.REGTYPE, tarfile.SYMTYPE, tarfile.DIRTYPE
        hard = tarfile.LNKTYPE
        cases: dict[str, list[tuple[str, bytes, str]]] = {
            "chain under links": [
                ("d", folder, ""),
                ("d/l", sym, ".."),
                ("d/l/e", sym, ".."),
                ("d/l/e/f", sym, "../.."),
                ("d/l/e/f/pwn.txt", file, ""),
            ],
            "file under a link": [("d/l", sym, "."), ("d/l/pwn.txt", file, "")],
            "file replacing a link": [("l", sym, "d"), ("l", file, "")],
            "target through a link": [("d/l", sym, ".."), ("x", sym, "d/l/../pwn.txt")],
            "link where a target passes": [
                ("s", sym, "d/x/../../pwn.txt"),
                ("d/x", sym, "../q"),
            ],
            # The symlink resolves inside, but a copy of it at the top would point at the
            # victim outside, and extraction would then chmod the victim through it.
            "hard link to a symlink": [
                ("victim.txt", file, ""),
                ("a/b/c", folder, ""),
                ("a/b/c/s", sym, "../../../victim.txt"),
                ("h", hard, "a/b/c/s"),
            ],
            "hard link to a hard link": [("f", file, ""), ("h1", hard, "f"), ("h2", hard, "h1")],
            "hard link to a later member": [("h", hard, "f"), ("f", file, "")],
            "hard link to a directory": [("d", folder, ""), ("h", hard, "d")],
            "hard link to a missing member": [("h", hard, "nowhere.txt")],
            "hard link under a link": [("d/f", file, ""), ("e", sym, "d"), ("h", hard, "e/f")],
        }
        dest = self.tmp / "a" / "b" / "c" / "out" / "src"
        victim = self.tmp / "a" / "b" / "victim.txt"  # where the copied symlink would point
        victim.parent.mkdir(parents=True)
        victim.write_bytes(b"outside\n")
        victim.chmod(0o600)
        for filtered in (True, False):
            with contextlib.nullcontext() if filtered else _without_data_filter():
                for label, entries in cases.items():
                    with self.subTest(label, filtered=filtered):
                        bad = self.tmp / "chain.tar.gz"
                        bad.write_bytes(_ordered_tarball(entries))
                        with self.assertRaises(fx.FetchError):
                            fx.unpack(bad, dest, "sha")
                        self.assertFalse(dest.exists())
                        self.assertFalse(dest.with_name("src.part").exists())
                        self.assertEqual(list(self.tmp.rglob("pwn.txt")), [])
                        self.assertEqual(victim.read_bytes(), b"outside\n")
                        self.assertEqual(victim.stat().st_mode & 0o777, 0o600)

    def test_without_data_filters_any_link_is_refused(self) -> None:
        file, sym, folder = tarfile.REGTYPE, tarfile.SYMTYPE, tarfile.DIRTYPE
        # Exact-name bookkeeping misses `d/L` = `d/l` on a case-insensitive file system.
        case_variant = [
            ("d", folder, ""),
            ("d/l", sym, ".."),
            ("d/L/e", sym, ".."),
            ("d/L/E/pwn.txt", file, ""),
        ]
        harmless = [("top/data/a.txt", file, ""), ("top/web/data", sym, "../data")]
        plain = [("top/a.txt", file, "")]
        dest = self.tmp / "a" / "b" / "out" / "src"
        archive = self.tmp / "links.tar.gz"
        with _without_data_filter():
            for label, entries in (("case variant", case_variant), ("harmless", harmless)):
                with self.subTest(label):
                    archive.write_bytes(_ordered_tarball(entries))
                    with self.assertRaisesRegex(fx.FetchError, r"is a link; .*3\.11\.4"):
                        fx.unpack(archive, dest, "sha")
                    self.assertFalse(dest.exists())
                    self.assertEqual(list(self.tmp.rglob("pwn.txt")), [])
            archive.write_bytes(_ordered_tarball(plain))
            self.assertTrue(fx.unpack(archive, dest, "plain"))
            self.assertEqual((dest / "top" / "a.txt").read_bytes(), b"x")
        archive.write_bytes(_ordered_tarball(harmless))
        self.assertTrue(fx.unpack(archive, dest, "harmless"))
        self.assertEqual((dest / "top" / "web" / "data" / "a.txt").read_bytes(), b"x")

    def test_link_inside_the_archive_is_kept(self) -> None:
        archive = self.tmp / "links.tar.gz"
        _tarball(archive, {"top/data/a.txt": b"a"}, {"top/web/data": "../data"})
        dest = self.tmp / "out" / "src"
        self.assertTrue(fx.unpack(archive, dest, "sha"))
        self.assertEqual((dest / "top" / "web" / "data" / "a.txt").read_text(), "a")
        self.assertFalse(fx.unpack(archive, dest, "sha"))
        hard = self.tmp / "hard.tar.gz"
        hard.write_bytes(
            _ordered_tarball(
                [("top/a.txt", tarfile.REGTYPE, ""), ("top/h", tarfile.LNKTYPE, "top/a.txt")]
            )
        )
        self.assertTrue(fx.unpack(hard, dest, "sha2"))
        self.assertEqual((dest / "top" / "h").read_bytes(), b"x")


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- stdlib signature
        return


class CassetteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        # Built at run time so no secret-shaped literal sits in the source.
        self.key = "sk-" + "Q7" * 12
        self.token = "tok" + "9x" * 12

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_redact_hides_secret_keys_and_strings(self) -> None:
        body = {
            "model": "m",
            "api_key": self.key,
            "extra_headers": {"Authorization": "Bearer " + self.token, "X-Api-Key": "v"},
            "messages": [{"role": "user", "content": f"use {self.key} please"}],
            "max_tokens": 5,
        }
        clean = redact(body)
        text = json.dumps(clean)
        self.assertNotIn(self.key, text)
        self.assertNotIn(self.token, text)
        self.assertEqual(clean["api_key"], REDACTED)
        self.assertEqual(clean["extra_headers"]["X-Api-Key"], REDACTED)
        self.assertEqual(clean["max_tokens"], 5)
        self.assertEqual(clean["messages"][0]["content"], f"use {REDACTED} please")

    def test_request_key_ignores_transport_fields_and_secrets(self) -> None:
        body = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
        same = body | {"stream": True, "stream_options": {"include_usage": True}}
        self.assertEqual(request_key(body), request_key(same))
        self.assertEqual(request_key(body | {"api_key": "a"}), request_key(body | {"api_key": "b"}))
        self.assertNotEqual(request_key(body), request_key(body | {"temperature": 0}))

    def test_record_then_replay_through_the_shim(self) -> None:
        cassette = self.tmp / "run.jsonl"
        recorder = Recorder(ScriptedModel(["ls"], final="bye"), cassette)
        first = {
            "model": "m",
            "messages": [{"role": "user", "content": "go"}],
            "tools": [SHELL_TOOL],
        }
        recorded = []
        with WireShim(recorder) as shim:
            status, reply = _post(shim.url, first, {"authorization": "Bearer " + self.token})
            recorded.append((status, reply))
            call = reply["choices"][0]["message"]
            second = first | {
                "messages": [
                    *first["messages"],
                    call,
                    {"role": "tool", "tool_call_id": call["tool_calls"][0]["id"], "content": "a"},
                ]
            }
            recorded.append(_post(shim.url, second))
        self.assertEqual(recorder.calls, 2)
        text = cassette.read_text()
        self.assertNotIn(self.token, text)
        self.assertNotIn('"go"', text)
        entries = read_cassette(cassette)
        self.assertEqual([e["index"] for e in entries], [0, 1])
        self.assertNotIn("messages", entries[0])

        replay = Replay(cassette)
        with WireShim(replay) as shim:
            self.assertEqual(_post(shim.url, second), recorded[1])
            self.assertEqual(_post(shim.url, first), recorded[0])
            status, error = _post(shim.url, first)
            self.assertEqual(status, 404)
            self.assertEqual(error["error"]["type"], "cassette_miss")
            other = first | {"messages": [{"role": "user", "content": "else"}]}
            self.assertEqual(_post(shim.url, other)[0], 404)
        self.assertEqual((replay.served, replay.remaining, len(replay.misses)), (2, 0, 2))

    def test_keep_messages_records_the_redacted_messages(self) -> None:
        cassette = self.tmp / "run.jsonl"
        recorder = Recorder(ScriptedModel([], final="ok"), cassette, keep_messages=True)
        recorder({"model": "m", "messages": [{"role": "user", "content": f"key {self.key}"}]})
        entry = read_cassette(cassette)[0]
        self.assertEqual(entry["messages"], [{"role": "user", "content": f"key {REDACTED}"}])
        self.assertNotIn(self.key, cassette.read_text())

    def test_recorder_writes_timing_that_replay_ignores(self) -> None:
        cassette = self.tmp / "run.jsonl"
        ticks = iter([10.0, 10.25, 20.0, 20.0005])
        moments = iter(
            [
                datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC),
                datetime(2026, 1, 2, 4, 4, 5, tzinfo=timezone(timedelta(hours=1))),
            ]
        )
        recorder = Recorder(
            ScriptedModel([], final="ok"),
            cassette,
            now=lambda: next(moments),
            clock=lambda: next(ticks),
        )
        body = {"model": "m", "messages": [{"role": "user", "content": "go"}]}
        status, reply = recorder(body)
        recorder(body | {"temperature": 0})
        first, second = read_cassette(cassette)
        self.assertEqual(first["started_at"], "2026-01-02T03:04:05.678Z")
        self.assertEqual(second["started_at"], "2026-01-02T03:04:05.000Z")
        self.assertEqual((first["elapsed_ms"], second["elapsed_ms"]), (250.0, 0.5))
        self.assertIsInstance(second["elapsed_ms"], float)
        self.assertEqual(first["key"], request_key(body))
        untimed = entry_for(0, body, status, reply)
        self.assertEqual({k: v for k, v in first.items() if k not in TIMING}, untimed)
        self.assertTrue(TIMING.isdisjoint(untimed))
        replay = Replay(cassette)
        self.assertEqual(replay(body), (status, reply))

    def test_real_clock_timing_and_untimed_cassettes_replay(self) -> None:
        cassette = self.tmp / "run.jsonl"
        body = {"model": "m", "messages": [{"role": "user", "content": "go"}]}
        Recorder(ScriptedModel([], final="ok"), cassette)(body)
        entry = read_cassette(cassette)[0]
        self.assertRegex(entry["started_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertGreaterEqual(entry["elapsed_ms"], 0.0)
        # A cassette written before the timing fields existed still replays.
        old = self.tmp / "old.jsonl"
        lines = cassette.read_text().splitlines()
        legacy = {k: v for k, v in json.loads(lines[1]).items() if k not in TIMING}
        old.write_text(lines[0] + "\n" + json.dumps(legacy) + "\n")
        self.assertTrue(TIMING.isdisjoint(read_cassette(old)[0]))
        self.assertEqual(Replay(old)(body)[1], entry["response"])

    def test_recorder_refuses_a_used_cassette(self) -> None:
        cassette = self.tmp / "run.jsonl"
        cassette.write_text("old\n")
        with self.assertRaises(ValueError):
            Recorder(ScriptedModel([]), cassette)
        with self.assertRaises(ValueError):
            Replay(cassette)


def _book(*builds: tuple[str, Any]) -> dict[str, Target]:
    book: dict[str, Target] = {}
    for name, build in builds:
        target(name, tier=0, description=name, registry=book)(build)
    return book


def _good(ctx: Context) -> Table:
    (ctx.scratch / "work.txt").write_text("scratch is writable")
    return Table("Good", ("a", "b|c"), (("1", "x|y"), ("2", "line\nbreak")), ("note",))


def _broken(ctx: Context) -> Table:
    raise RuntimeError("boom")


def _problem(ctx: Context) -> Table:
    return Table("Problem", ("a",), (("1",),), problems=("expected 2",))


class TargetTests(unittest.TestCase):
    def test_tables_are_byte_identical_across_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digests = []
            for run in ("one", "two"):
                logged: list[str] = []
                ok, ran = run_tier(
                    0,
                    root=root,
                    out=root / run,
                    cache=root / "cache",
                    registry=_book(("good", _good)),
                    log=logged.append,
                )
                self.assertTrue(ok)
                self.assertEqual([t.name for t in ran], ["good"])
                self.assertFalse(any(tmp in line for line in logged), logged)
                files = sorted((root / run).iterdir())
                self.assertEqual([f.name for f in files], ["good.csv", "good.md"])
                digests.append([hashlib.sha256(f.read_bytes()).hexdigest() for f in files])
            self.assertEqual(digests[0], digests[1])
            markdown = (root / "one" / "good.md").read_text()
            self.assertIn("| 1 | x\\|y |", markdown)
            self.assertIn("`hcp-repro run --tier 0`", markdown)
            self.assertNotIn(tmp, markdown)
            self.assertEqual(
                (root / "one" / "good.csv").read_bytes(), b'a,b|c\n1,x|y\n2,"line\nbreak"\n'
            )

    def test_a_failing_target_fails_the_run_but_not_the_others(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logged: list[str] = []
            book = _book(("broken", _broken), ("problem", _problem), ("good", _good))
            ok, ran = run_tier(
                0, root=root, out=root / "t", cache=root, registry=book, log=logged.append
            )
            self.assertFalse(ok)
            self.assertEqual(len(ran), 3)
            self.assertEqual(
                sorted(p.name for p in (root / "t").iterdir()),
                ["good.csv", "good.md", "problem.csv", "problem.md"],
            )
            self.assertTrue(any("ERROR RuntimeError: boom" in line for line in logged))
            self.assertTrue(any("PROBLEM expected 2" in line for line in logged))

    def test_registration_checks(self) -> None:
        book = _book(("good", _good))
        with self.assertRaises(ValueError):
            target("good", tier=0, description="again", registry=book)(_good)
        with self.assertRaises(ValueError):
            target("other", tier=3, description="no such tier", registry=book)
        with self.assertRaises(ValueError):
            Table("Bad", ("a", "b"), (("1",),))


class CliTests(unittest.TestCase):
    def _main(self, *argv: str, env: dict[str, str] | None = None) -> tuple[int, str]:
        out = io.StringIO()
        endpoint = {name for pair in cli.ENDPOINT_VARIABLES for name in pair}
        variables = {k: v for k, v in os.environ.items() if k not in endpoint}
        variables.update(env or {})
        with mock.patch.dict(os.environ, variables, clear=True):
            with redirect_stdout(out), redirect_stderr(out):
                status = cli.main(list(argv))
        return status, out.getvalue()

    def test_tiers_without_targets_and_without_an_endpoint(self) -> None:
        empty = mock.patch.dict(cli.REGISTRY, {}, clear=True)
        with empty:
            self.assertEqual(self._main("run", "--tier", "1")[0], cli.EXIT_NO_TARGETS)
            status, text = self._main("run", "--tier", "2")
            self.assertEqual(status, cli.EXIT_NO_ENDPOINT)
            self.assertIn(cli.BASE_URL_ENV, text)
            env = {cli.BASE_URL_ENV: "http://127.0.0.1:9/v1"}
            self.assertEqual(self._main("run", "--tier", "2", env=env)[0], cli.EXIT_NO_TARGETS)
            self.assertEqual(self._main("run", "--tier", "0")[0], cli.EXIT_NO_TARGETS)

    def test_tier_2_falls_back_to_the_probe_variables_and_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(cli.REGISTRY, {}, clear=True):
            env = {cli.MODEL_BASE_URL_ENV: "http://127.0.0.1:9/v1"}
            self.assertEqual(self._main("run", "--tier", "2", env=env)[0], cli.EXIT_NO_TARGETS)
            env_file = Path(tmp) / "endpoint.env"
            env_file.write_text(
                "# probe settings\nexport HCP_MODEL_BASE_URL='http://127.0.0.1:9/v1'\n",
                encoding="utf-8",
            )
            status, _ = self._main("--env-file", str(env_file), "run", "--tier", "2")
            self.assertEqual(status, cli.EXIT_NO_TARGETS)
            missing = str(Path(tmp) / "absent.env")
            status, text = self._main("--env-file", missing, "run", "--tier", "2")
            self.assertEqual(status, cli.EXIT_USAGE)
            self.assertIn("cannot read --env-file", text)

    def test_endpoint_resolution_order_and_key_pairing(self) -> None:
        url, other, key = "http://127.0.0.1:9/v1", "http://127.0.0.1:8/v1", "k-" + "x" * 12
        repro = {cli.BASE_URL_ENV: url}
        model = {cli.MODEL_BASE_URL_ENV: other, cli.MODEL_API_KEY_ENV: key}
        resolved = cli.resolve_endpoint({**repro, **model})
        assert resolved is not None
        # The probe's key is not sent to the HCP_REPRO_* base URL.
        self.assertEqual((resolved.base_url, resolved.api_key), (url, ""))
        resolved = cli.resolve_endpoint(repro, model)
        assert resolved is not None
        self.assertEqual((resolved.base_url, resolved.api_key), (other, key))
        self.assertEqual(resolved.source, f"{cli.MODEL_BASE_URL_ENV} from --env-file")
        self.assertNotIn(key, repr(resolved))
        resolved = cli.resolve_endpoint({cli.MODEL_API_KEY_ENV: key}, upstream=url)
        assert resolved is not None
        self.assertEqual((resolved.base_url, resolved.api_key), (url, key))
        self.assertIsNone(cli.resolve_endpoint({cli.MODEL_API_KEY_ENV: key}, {}))

    def test_record_takes_the_endpoint_from_an_env_file_and_never_prints_the_key(self) -> None:
        key = "sk-" + "test" * 6
        url = "http://127.0.0.1:9/v1"
        seen: list[tuple[str, str]] = []

        def upstream(base_url: str, api_key: str) -> Any:
            seen.append((base_url, api_key))
            return lambda body: (200, {})

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "endpoint.env"
            env_file.write_text(
                f'HCP_MODEL_BASE_URL={url}\nHCP_MODEL_API_KEY="{key}"\nHCP_MODEL_NAMES=m\n',
                encoding="utf-8",
            )
            with (
                mock.patch.object(cli, "http_upstream", upstream),
                mock.patch.object(cli, "_serve", lambda shim, what: None),
            ):
                args = ("--env-file", str(env_file), "record", "--cassette")
                status, text = self._main(*args, str(Path(tmp) / "a.jsonl"))
                self.assertEqual(status, cli.EXIT_OK, text)
                status, text2 = self._main(
                    *args, str(Path(tmp) / "b.jsonl"), "--upstream", "http://127.0.0.1:7/v1"
                )
                self.assertEqual(status, cli.EXIT_OK, text2)
                status, text3 = self._main(
                    "record", "--cassette", str(Path(tmp) / "c.jsonl"), env={cli.API_KEY_ENV: key}
                )
                self.assertEqual(status, cli.EXIT_NO_ENDPOINT)
        self.assertEqual(seen, [(url, key), ("http://127.0.0.1:7/v1", key)])
        for output in (text, text2, text3):
            self.assertNotIn(key, output)
        self.assertIn(f"upstream from {cli.MODEL_BASE_URL_ENV} from --env-file", text)

    def test_usage_errors(self) -> None:
        self.assertEqual(self._main()[0], cli.EXIT_USAGE)
        self.assertEqual(self._main("run", "--tier", "7")[0], cli.EXIT_USAGE)
        self.assertEqual(self._main("run", "--tier", "0", "--target", "nope")[0], cli.EXIT_USAGE)
        self.assertEqual(
            self._main("run", "--tier", "1", "--target", "kit_summary")[0], cli.EXIT_USAGE
        )

    def test_list_names_the_tier_0_targets(self) -> None:
        status, text = self._main("list")
        self.assertEqual(status, cli.EXIT_OK)
        for name in ("kit_summary", "binding_matrix_fake", "adapter_loc"):
            self.assertIn(f"tier 0: {name}:", text)

    def test_fetch_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "demo-1.0.tar.gz"
            _tarball(archive, {"demo-1.0/a.txt": b"a"})
            good = _manifest(root / "good.json", _pin(archive, archive.as_uri()))
            args = ("--root", tmp, "fetch", "--cache", str(root / "cache"), "--manifest")
            status, text = self._main(*args, str(good))
            self.assertEqual(status, cli.EXIT_OK, text)
            self.assertIn("downloaded: cache/demo/demo-1.0.tar.gz", text)
            self.assertIn("cached copy reused", self._main(*args, str(good))[1])
            bad = _manifest(root / "bad.json", _pin(archive, archive.as_uri(), sha256="0" * 64))
            self.assertEqual(self._main(*args, str(bad))[0], cli.EXIT_CHECKSUM)
            self.assertEqual(self._main(*args, str(root / "missing.json"))[0], cli.EXIT_USAGE)
            self.assertEqual(self._main(*args, str(good), "--only", "x")[0], cli.EXIT_USAGE)

    def test_a_broken_http_response_fails_one_dataset_and_the_next_is_fetched(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatedChunkedHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                archive = root / "demo-1.0.tar.gz"
                _tarball(archive, {"demo-1.0/a.txt": b"a"})
                url = f"http://127.0.0.1:{server.server_address[1]}/demo-1.0.tar.gz"
                manifest = _manifest(
                    root / "datasets.json",
                    _pin(archive, url, name="broken"),
                    _pin(archive, archive.as_uri()),
                )
                cache = root / "cache"
                args = ("--root", tmp, "fetch", "--cache", str(cache), "--manifest")
                status, text = self._main(*args, str(manifest))
                self.assertEqual(status, cli.EXIT_FAILED, text)
                self.assertIn("[broken] FAILED: broken: download failed: IncompleteRead", text)
                self.assertIn("downloaded: cache/demo/demo-1.0.tar.gz", text)
                self.assertNotIn("Traceback", text)
                self.assertEqual(list((cache / "broken").iterdir()), [])
        finally:
            server.shutdown()
            server.server_close()

    def test_http_protocol_errors_are_fetch_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "demo-1.0.tar.gz"
            _tarball(archive, {"demo-1.0/a.txt": b"a"})
            dataset = _pin(archive, "https://example.invalid/demo-1.0.tar.gz")
            error = http.client.BadStatusLine("")
            with self.assertRaisesRegex(fx.FetchError, "download failed: BadStatusLine"):
                fx.fetch(dataset, root / "cache", opener=mock.Mock(side_effect=error))
            self.assertEqual(list((root / "cache" / "demo").iterdir()), [])


class _TruncatedChunkedHandler(BaseHTTPRequestHandler):
    """Starts a chunked response and closes the connection in the middle of a chunk."""

    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.write(b"400\r\n" + b"x" * 16)
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 -- stdlib signature
        pass


if __name__ == "__main__":
    unittest.main()
