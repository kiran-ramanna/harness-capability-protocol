"""``hcp-repro``: fetch the pinned datasets, regenerate tables, record and replay cassettes.

::

    hcp-repro [--root DIR] [--env-file FILE] [--targets FILE ...] COMMAND ...
    hcp-repro fetch [--only NAME ...] [--cache DIR] [--no-extract]
    hcp-repro run --tier 0|1|2 [--target NAME ...] [--out DIR] [--cassettes DIR]
    hcp-repro seal DIR
    hcp-repro list
    hcp-repro record --cassette FILE [--upstream URL] [--port N] [--keep-messages]
    hcp-repro replay --cassette FILE [--port N]

Paths default to the repository layout under ``--root`` (default: the current
directory): the manifest ``repro/datasets.json``, the cache ``repro/.cache`` and the
tables ``repro/tables``. Tier 1 reads recorded runs, which are not in git, from
``--cassettes DIR`` (default ``repro/cassettes``): each tier-1 target names input folders
``DIR/<input>``, sealed beforehand with ``seal`` (which writes ``INDEX.json``, the size and
SHA-256 of every file; :mod:`harness_sdk.repro.inputs`). ``--targets FILE`` (repeatable)
imports a Python file that registers more targets, such as an experiment's own table
builder kept next to its runner. ``record`` forwards to
``--upstream`` (default: the endpoint below) with its API key, which is never written or
printed.

The endpoint is the first base URL found among ``HCP_REPRO_BASE_URL`` and then
``HCP_MODEL_BASE_URL`` (the endpoint probe's name), read first from ``--env-file`` and then
from the environment; its key is the matching ``HCP_REPRO_API_KEY`` or ``HCP_MODEL_API_KEY``
from the same place, so a key is only sent to the base URL it was given with. With
``--upstream``, the key is the first non-empty one in the same order. ``--env-file`` reads
``KEY=VALUE`` lines (``#`` comments, an optional ``export`` and quotes allowed).

Exit status: 0 success; 1 a target or a download failed; 2 usage error (an unreadable
``--env-file`` or a ``--targets`` file that fails to load included); 3 no targets are
registered for the tier; 4 tier 2 or ``record`` without an endpoint; 5 a download or a
cached file does not match its pinned checksum; 6 a replay missed a request; 7 a tier-1
input folder is missing or not sealed (or ``seal`` failed).
"""

from __future__ import annotations

import argparse
import os
import platform
import signal
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

import harness_sdk
from harness_sdk.adapters.shim import WireShim, http_upstream
from harness_sdk.repro import experiments as _experiments  # noqa: F401 -- registers tier 1
from harness_sdk.repro import fetch as fx
from harness_sdk.repro.cassette import Recorder, Replay
from harness_sdk.repro.inputs import INDEX_NAME, InputError, seal
from harness_sdk.repro.targets import DEFAULT_INPUTS, REGISTRY, TIERS, load_targets, run_tier

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_NO_TARGETS = 3
EXIT_NO_ENDPOINT = 4
EXIT_CHECKSUM = 5
EXIT_REPLAY_MISS = 6
EXIT_NO_INPUTS = 7

BASE_URL_ENV = "HCP_REPRO_BASE_URL"
API_KEY_ENV = "HCP_REPRO_API_KEY"
#: The endpoint probe's names, used when the ``HCP_REPRO_*`` pair is not set.
MODEL_BASE_URL_ENV = "HCP_MODEL_BASE_URL"
MODEL_API_KEY_ENV = "HCP_MODEL_API_KEY"
ENDPOINT_VARIABLES = ((BASE_URL_ENV, API_KEY_ENV), (MODEL_BASE_URL_ENV, MODEL_API_KEY_ENV))
PROG = "hcp-repro"

NO_TARGETS = {
    1: "no tier-1 targets registered",
    2: "no tier-2 targets registered yet",
}
NO_ENDPOINT = (
    f"tier 2 needs an OpenAI-compatible endpoint: set {BASE_URL_ENV} or {MODEL_BASE_URL_ENV}"
    " (or give --env-file)"
)


@dataclass(frozen=True)
class Endpoint:
    """A resolved endpoint. ``source`` names where it came from; the key is never shown."""

    base_url: str
    api_key: str = field(repr=False)
    source: str


def read_env_file(path: Path) -> dict[str, str]:
    """``KEY=VALUE`` lines, read the way the endpoint probe reads its file.

    Blank lines, ``#`` comments and lines without ``=`` are skipped; a leading ``export``
    and one pair of matching quotes around the value are removed. Raises ``OSError``.
    """
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def resolve_endpoint(
    environ: Mapping[str, str],
    env_file: Mapping[str, str] | None = None,
    *,
    upstream: str | None = None,
) -> Endpoint | None:
    """The endpoint to use, or ``None`` when no base URL is set anywhere.

    Places are searched in order: ``env_file`` (when given), then ``environ``; in each, the
    ``HCP_REPRO_*`` pair and then the ``HCP_MODEL_*`` pair. Without ``upstream``, the first
    non-empty base URL wins and its key comes from the same pair in the same place. With
    ``upstream``, that URL is used and the key is the first non-empty key in that order.
    """
    places: list[tuple[str, Mapping[str, str]]] = []
    if env_file is not None:
        places.append(("--env-file", env_file))
    places.append(("environment", environ))
    ordered = [
        (place, values, url_name, key_name)
        for place, values in places
        for url_name, key_name in ENDPOINT_VARIABLES
    ]
    if upstream:
        for place, values, _, key_name in ordered:
            key = values.get(key_name, "").strip()
            if key:
                return Endpoint(upstream, key, f"--upstream, key {key_name} from {place}")
        return Endpoint(upstream, "", "--upstream, no key")
    for place, values, url_name, key_name in ordered:
        base_url = values.get(url_name, "").strip()
        if base_url:
            key = values.get(key_name, "").strip()
            return Endpoint(base_url, key, f"{url_name} from {place}")
    return None


def _endpoint(args: argparse.Namespace) -> Endpoint | None:
    upstream: str | None = getattr(args, "upstream", None)
    return resolve_endpoint(os.environ, args.env_values, upstream=upstream)


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _header(command: str) -> None:
    print(f"{PROG} {command}: started {_stamp()}")
    print(
        f"{PROG}: harness-capability-protocol {harness_sdk.__version__}, Python "
        f"{platform.python_version()} ({platform.python_implementation()}), "
        f"{platform.system()} {platform.machine()}"
    )


def _shown(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def cmd_fetch(args: argparse.Namespace) -> int:
    root: Path = args.root
    manifest: Path = args.manifest or root / "repro" / "datasets.json"
    cache: Path = args.cache or root / "repro" / ".cache"
    if not manifest.is_file():
        print(
            f"{PROG} fetch: no dataset manifest at {manifest}; run from the repository root "
            "or pass --root (or --manifest)",
            file=sys.stderr,
        )
        return EXIT_USAGE
    _header("fetch")
    try:
        datasets = fx.select(fx.load_manifest(manifest), args.only)
    except fx.FetchError as error:
        print(f"{PROG} fetch: {error}", file=sys.stderr)
        return EXIT_USAGE
    status = EXIT_OK
    for dataset in datasets:
        print(f"[{dataset.name}] {dataset.version}: {dataset.url}")
        try:
            result = fx.fetch(dataset, cache, extract=not args.no_extract, timeout_s=args.timeout)
        except fx.ChecksumMismatch as error:
            print(f"[{dataset.name}] REFUSED: {error}")
            status = EXIT_CHECKSUM
            continue
        except fx.FetchError as error:
            print(f"[{dataset.name}] FAILED: {error}")
            status = status or EXIT_FAILED
            continue
        action = "downloaded" if result.downloaded else "cached copy reused"
        print(
            f"[{dataset.name}]   {action}: {_shown(result.archive, root)} "
            f"({dataset.size} bytes, sha256 {dataset.sha256} verified)"
        )
        if result.extracted is not None:
            unpacked = "unpacked" if result.unpacked else "already unpacked"
            print(f"[{dataset.name}]   {unpacked}: {_shown(result.extracted, root)}")
    print(f"{PROG} fetch: finished {_stamp()}, exit {status}")
    return status


def cmd_run(args: argparse.Namespace) -> int:
    tier: int = args.tier
    root: Path = args.root
    if tier == 2:
        endpoint = _endpoint(args)
        if endpoint is None:
            print(f"{PROG} run: {NO_ENDPOINT}", file=sys.stderr)
            return EXIT_NO_ENDPOINT
        # Tier-2 targets read the HCP_REPRO_* pair, whichever names supplied it.
        os.environ[BASE_URL_ENV] = endpoint.base_url
        os.environ[API_KEY_ENV] = endpoint.api_key
    unknown = [n for n in args.target if n not in REGISTRY]
    if unknown:
        print(f"{PROG} run: unknown target(s) {unknown}; see '{PROG} list'", file=sys.stderr)
        return EXIT_USAGE
    wrong = [n for n in args.target if REGISTRY[n].tier != tier]
    if wrong:
        print(f"{PROG} run: target(s) {wrong} are not tier {tier}", file=sys.stderr)
        return EXIT_USAGE
    if not any(t.tier == tier for t in REGISTRY.values()):
        print(f"{PROG} run: {NO_TARGETS.get(tier, f'no tier-{tier} targets')}", file=sys.stderr)
        return EXIT_NO_TARGETS
    out: Path = args.out or root / "repro" / "tables"
    cache: Path = args.cache or root / "repro" / ".cache"
    inputs: Path = args.cassettes or root / DEFAULT_INPUTS
    selected = [
        t for t in REGISTRY.values() if t.tier == tier and t.name in (args.target or [t.name])
    ]
    absent = [
        f"{t.name}: {inputs / name}{'' if (inputs / name).is_dir() else ' (missing)'}"
        for t in selected
        for name in t.inputs
        if not (inputs / name / INDEX_NAME).is_file()
    ]
    if absent:
        print(
            f"{PROG} run: tier-1 input folder(s) missing or not sealed:\n  "
            + "\n  ".join(absent)
            + f"\nRecorded runs are not in git. Put each run under --cassettes DIR "
            f"(default {DEFAULT_INPUTS}) as DIR/<input>/, then '{PROG} seal DIR/<input>'.",
            file=sys.stderr,
        )
        return EXIT_NO_INPUTS
    _header(f"run --tier {tier}")
    ok, ran = run_tier(tier, root=root, out=out, cache=cache, inputs=inputs, names=args.target)
    status = EXIT_OK if ok else EXIT_FAILED
    print(f"{PROG} run --tier {tier}: {len(ran)} target(s), finished {_stamp()}, exit {status}")
    return status


def cmd_list(args: argparse.Namespace) -> int:
    del args
    for tier in TIERS:
        targets = [t for t in REGISTRY.values() if t.tier == tier]
        if not targets:
            print(f"tier {tier}: {NO_TARGETS.get(tier, 'no targets')}")
        for item in targets:
            print(f"tier {tier}: {item.name}: {item.description}")
            if item.inputs:
                print(f"  inputs: {', '.join(item.inputs)}; tables: {', '.join(item.tables)}")
    return EXIT_OK


def cmd_seal(args: argparse.Namespace) -> int:
    try:
        index = seal(args.directory)
    except InputError as error:
        print(f"{PROG} seal: {error}", file=sys.stderr)
        return EXIT_NO_INPUTS
    print(f"{PROG} seal: wrote {index}")
    return EXIT_OK


def _serve(shim: WireShim, what: str) -> None:
    stop = threading.Event()

    def handle(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        stop.set()

    previous = signal.signal(signal.SIGTERM, handle)
    with shim:
        print(f"{PROG}: {what} on {shim.url} (Ctrl-C to stop)", flush=True)
        try:
            stop.wait()
        except KeyboardInterrupt:
            pass
        finally:
            signal.signal(signal.SIGTERM, previous)


def cmd_record(args: argparse.Namespace) -> int:
    endpoint = _endpoint(args)
    if endpoint is None:
        print(
            f"{PROG} record: give --upstream or --env-file, or set {BASE_URL_ENV} or "
            f"{MODEL_BASE_URL_ENV}",
            file=sys.stderr,
        )
        return EXIT_NO_ENDPOINT
    cassette: Path = args.cassette
    try:
        upstream = Recorder(
            http_upstream(endpoint.base_url, endpoint.api_key),
            cassette,
            keep_messages=args.keep_messages,
        )
    except ValueError as error:
        print(f"{PROG} record: {error}", file=sys.stderr)
        return EXIT_USAGE
    print(f"{PROG} record: upstream from {endpoint.source}")
    _serve(WireShim(upstream, port=args.port), f"recording to {cassette}")
    print(f"{PROG} record: {upstream.calls} call(s) recorded to {cassette}")
    return EXIT_OK


def cmd_replay(args: argparse.Namespace) -> int:
    try:
        upstream = Replay(args.cassette)
    except (OSError, ValueError) as error:
        print(f"{PROG} replay: {error}", file=sys.stderr)
        return EXIT_USAGE
    _serve(WireShim(upstream, port=args.port), f"replaying {args.cassette}")
    print(
        f"{PROG} replay: served {upstream.served} of {upstream.total}, "
        f"{len(upstream.misses)} miss(es)"
    )
    return EXIT_REPLAY_MISS if upstream.misses else EXIT_OK


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(
        prog=PROG,
        description="Fetch the pinned datasets and regenerate the paper's tables by tier.",
    )
    top.add_argument(
        "--root", type=Path, default=Path("."), help="repository root (default: current directory)"
    )
    top.add_argument(
        "--env-file",
        type=Path,
        metavar="FILE",
        help=(
            f"KEY=VALUE file read before the environment for {BASE_URL_ENV}/{API_KEY_ENV} "
            f"or {MODEL_BASE_URL_ENV}/{MODEL_API_KEY_ENV}"
        ),
    )
    top.add_argument(
        "--targets",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="import FILE first so the targets it registers can run (repeatable)",
    )
    commands = top.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="download and check the pinned datasets")
    fetch.add_argument("--only", nargs="+", default=[], metavar="NAME", help="these datasets only")
    fetch.add_argument("--cache", type=Path, help="download cache (default <root>/repro/.cache)")
    fetch.add_argument("--manifest", type=Path, help="default <root>/repro/datasets.json")
    fetch.add_argument("--no-extract", action="store_true", help="download and check only")
    fetch.add_argument("--timeout", type=float, default=600.0, help="seconds per download")
    fetch.set_defaults(handler=cmd_fetch)

    run = commands.add_parser("run", help="regenerate the tables of one tier")
    run.add_argument("--tier", type=int, choices=TIERS, required=True)
    run.add_argument("--target", nargs="+", default=[], metavar="NAME", help="these targets only")
    run.add_argument("--out", type=Path, help="table directory (default <root>/repro/tables)")
    run.add_argument("--cache", type=Path, help="dataset cache (default <root>/repro/.cache)")
    run.add_argument(
        "--cassettes",
        type=Path,
        metavar="DIR",
        help=f"tier-1 input root: sealed DIR/<input>/ folders (default <root>/{DEFAULT_INPUTS})",
    )
    run.set_defaults(handler=cmd_run)

    sealing = commands.add_parser(
        "seal",
        help=f"write {INDEX_NAME} (size and SHA-256 of every file) into a tier-1 input folder",
    )
    sealing.add_argument("directory", type=Path, metavar="DIR")
    sealing.set_defaults(handler=cmd_seal)

    listing = commands.add_parser("list", help="list the registered targets")
    listing.set_defaults(handler=cmd_list)

    record = commands.add_parser("record", help="serve a recording gateway")
    record.add_argument("--cassette", type=Path, required=True, help="new cassette file")
    record.add_argument(
        "--upstream", help=f"OpenAI base URL (default ${BASE_URL_ENV}, then ${MODEL_BASE_URL_ENV})"
    )
    record.add_argument("--port", type=int, default=0, help="loopback port (default: any)")
    record.add_argument("--keep-messages", action="store_true", help="also write the messages")
    record.set_defaults(handler=cmd_record)

    replay = commands.add_parser("replay", help="serve a cassette back")
    replay.add_argument("--cassette", type=Path, required=True)
    replay.add_argument("--port", type=int, default=0, help="loopback port (default: any)")
    replay.set_defaults(handler=cmd_replay)
    return top


def main(argv: Sequence[str] | None = None) -> int:
    """The ``hcp-repro`` console script."""
    try:
        args = parser().parse_args(argv)
    except SystemExit as stop:
        return EXIT_USAGE if stop.code not in (0, None) else EXIT_OK
    args.env_values = None
    if args.env_file is not None:
        try:
            args.env_values = read_env_file(args.env_file)
        except OSError as error:
            reason = error.strerror or type(error).__name__
            print(f"{PROG}: cannot read --env-file {args.env_file}: {reason}", file=sys.stderr)
            return EXIT_USAGE
    for path in args.targets:
        try:
            load_targets(path)
        except Exception as error:  # noqa: BLE001 -- any failure is the file's, report it
            print(
                f"{PROG}: cannot load --targets {path}: {type(error).__name__}: {error}",
                file=sys.stderr,
            )
            return EXIT_USAGE
    status: int = args.handler(args)
    sys.stdout.flush()
    return status


__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "ENDPOINT_VARIABLES",
    "EXIT_CHECKSUM",
    "EXIT_FAILED",
    "EXIT_NO_ENDPOINT",
    "EXIT_NO_INPUTS",
    "EXIT_NO_TARGETS",
    "EXIT_OK",
    "EXIT_REPLAY_MISS",
    "EXIT_USAGE",
    "MODEL_API_KEY_ENV",
    "MODEL_BASE_URL_ENV",
    "Endpoint",
    "main",
    "parser",
    "read_env_file",
    "resolve_endpoint",
]
