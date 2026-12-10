# repro: the proof package

This folder holds the data side of `hcp-repro`, the command that regenerates the
paper's tables from this repository. The code is the importable module
`harness_sdk.repro` (installed with the library, standard library only); this folder
holds what the code reads and writes:

| Path | What it is |
|---|---|
| `datasets.json` | The pinned public datasets: URL, size and SHA-256 of each archive ([`DATASETS.md`](DATASETS.md) gives versions, licences and what is used). |
| `tables/` | The regenerated tables, one `<target>.md` and one `<target>.csv` per target. |
| `VERIFY.log` | The log of the last check from a clean copy: install into a fresh virtual environment, fetch, and run tier 0 twice. |
| `.cache/` | Dataset downloads (git-ignored; `--cache` moves it). |
| `cassettes/` | The default tier-1 input root (git-ignored; `--cassettes` moves it): one sealed folder per input set. |

`hcp-repro` works on a checkout of this repository, not on the installed package alone:
it reads `repro/datasets.json` and `tools/`. Run every command from the repository root,
or pass `--root <checkout>`.

## Tiers

| Tier | Needs | Status |
|---|---|---|
| 0 | Python, Bash and the usual Unix utilities (at least `find` and `touch`): no model, no API key, no network (after `fetch`) | `kit_summary`, `binding_matrix_fake`, `adapter_loc` |
| 1 | Python and the recorded runs (cassettes and episode records), sealed under `--cassettes DIR` | `e2_agentdojo`; more with `--targets FILE` |
| 2 | Any OpenAI-compatible endpoint (`HCP_REPRO_BASE_URL`, or `HCP_MODEL_BASE_URL`; see [The endpoint](#the-endpoint)) | none registered yet; exits 4 without an endpoint, 3 with one |

```sh
pip install .                      # in a checkout of this repository
hcp-repro fetch                    # download and check both datasets (about 116 MB)
hcp-repro run --tier 0             # regenerate the tier-0 tables into repro/tables/
hcp-repro list                     # every registered target, by tier
hcp-repro seal runs/e2_agentdojo   # seal a recorded run (writes INDEX.json)
hcp-repro run --tier 1 --cassettes runs --target e2_agentdojo
```

`hcp-repro run --tier 0` writes byte-identical tables on every run of the same
library: tables hold no timestamps, durations or absolute paths. The log on standard
output has those, and the SHA-256 of every file written. `--target NAME ...` runs some
targets only and `--out DIR` writes elsewhere.

The tier-0 targets:

- `kit_summary` runs the capability conformance kit (`harness_sdk.conformance`) in a
  child process and counts tests and outcomes per suite. Tests that need real
  harnesses (`HCP_CONFORM_E2E`, `HCP_ADAPTER_E2E`) are switched off.
- `binding_matrix_fake` runs every binding probe (`hcp conform`) against the bundled
  fake harness and its three deliberately broken fixtures, with a scripted model.
- `adapter_loc` counts the lines of each harness adapter with `tools/adapter_loc.py`.

A target fails the run (exit 1) when it raises or when it reports a problem: a kit test
that failed, the fake harness failing a probe, or a broken fixture failing none.

## Tier 1: tables from recorded runs

A live run cannot be repeated: the gateway is not seeded, and a harness's replay is tied to
its working folder and to the date in its system prompt. Tier 1 therefore does not re-run
the harness or the benchmark. It rebuilds an experiment's tables from what the run left
behind, after checking that those files are complete, unaltered and consistent with each
other:

1. **Sealed inputs.** A run's records and cassettes are not in git (publishing them is a
   separate decision). Copy them to `<DIR>/<input>/`, where `<DIR>` is the input root
   (`--cassettes DIR`, default `repro/cassettes/`) and `<input>` the name the target asks
   for, then `hcp-repro seal <DIR>/<input>`. `seal` writes `INDEX.json` (format
   `hcp-repro-inputs/1`): the path, size and SHA-256 of every file. A run refuses a folder
   that is missing or not sealed (exit 7) and, through the target, a file that was changed,
   removed or added after sealing (exit 1). `harness_sdk.repro.inputs.stage(DIR, files)`
   copies a chosen subset of a raw run (records and cassettes, not the harness's working
   folders) and seals it in one step.
2. **Records checked against cassettes.** Every episode record names its cassette and the
   cassette's SHA-256, written when the episode ended, so a record cannot be paired with
   another episode's cassette. `harness_sdk.repro.episodes.check_episode` then checks what
   the cassette can show: the number of model calls, the token totals and the final reply
   agree; every denial names a tool call the model asked for; the executed calls are, in
   order, allowed calls the model asked for. A disagreement is a problem and fails the run.
3. **Tables.** Scores the cassette cannot show (a benchmark's check of the environment after
   the episode) come from the records, and each table's notes say so. Intervals use a
   seeded bootstrap (`episodes.bootstrap`, `random.Random` with a string seed), so the
   tables are byte-identical on every run.

What tier 1 verifies: the tables follow from the sealed records by the registered analysis,
and the records agree with the model traffic. What it does not: that the benchmark scored
the episodes correctly (a separate re-scoring step, which needs the benchmark, does that)
and that a new live run would give the same numbers.

The registered tier-1 target is `e2_agentdojo` (`harness_sdk.repro.experiments.e2`), whose
input folder `e2_agentdojo` holds the E2 runner's records (`<episode>.json`, format
`e2-episode/1`), their cassettes (`<episode>.agent.jsonl`) and `divergence.json`. It writes
`e2_security`, `e2_benign`, `e2_contrasts`, `e2_denials`, `e2_capability`, `e2_health` and
`e2_divergence`. An experiment whose table builder needs more than the standard library
keeps it next to its runner and loads it with `--targets FILE` (repeatable), which imports
the file so its `@target` registrations count:

```sh
hcp-repro --targets experiments/e3/make_tables.py run --tier 1 --cassettes runs --target e3_tau2
```

A `--targets` file that fails to import exits 2 and registers nothing.

## Fetch

`hcp-repro fetch [--only NAME ...] [--cache DIR] [--no-extract]` downloads each archive
in `datasets.json` to `<cache>/<name>/<filename>`, checks its size and SHA-256, and
unpacks it into `<cache>/<name>/src/`. It is idempotent: a cached archive that matches
is reused and an unpacked tree is kept. It refuses, with exit 5:

- a download that does not match its pin (the partial file is deleted);
- a cached archive that does not match (it is left in place; delete it to fetch again).

Unpacking refuses archive members with absolute paths, `..`, or links that point out of
the target folder, and, so that a chain of links cannot reach out, any member placed under
or reusing the name of a link made earlier in the archive, a link whose target passes
through an earlier link, and a link made where an earlier link's target passes. A hard
link must name a regular file that came earlier in the archive and is not, and is not
under, a link; hard links to symlinks, hard links, directories, or later or missing members
are refused. These checks run before anything is written, on every supported Python.
They compare names exactly, which a case-insensitive file system (the macOS and Windows
defaults) can defeat, so the rest depends on the Python version: on 3.11.4 and later
`tarfile`'s `data` extraction filter is applied as well; on 3.11.0 to 3.11.3, which lack
it, an archive holding any symlink or hard link is refused (the τ²-bench archive has one
symlink, so unpacking it needs 3.11.4 or later; `fetch --no-extract` still downloads and
checks it). A download cut off by a protocol error (for example a truncated response) is reported as
failed and the next dataset is fetched.

## Adding a target

A target is one function. Register it in `src/harness_sdk/repro/targets.py` (or in any
module imported before the run):

```python
from harness_sdk.repro.targets import Context, Table, target

@target("my_table", tier=0, description="what the table shows")
def my_table(ctx: Context) -> Table:
    rows = (("a", "1"), ("b", "2"))          # computed from library code or ctx.cache
    return Table("My table", ("Name", "Value"), rows, notes=("How to read it.",))
```

`hcp-repro run --tier 0` then writes `repro/tables/my_table.md` and `my_table.csv`.
`ctx.root` is the repository root, `ctx.scratch` an empty folder deleted after the
target, and `ctx.cache` the dataset cache. Keep the table deterministic (sort what you
iterate; no times or absolute paths), and return `problems=("...",)` for a result that
should fail the run. A tier-2 target reads `HCP_REPRO_BASE_URL` (and `HCP_REPRO_API_KEY`),
which `run --tier 2` sets from the resolved endpoint.

A tier-1 target names its input folders and its tables, and returns one table per name:

```python
from harness_sdk.repro.targets import Context, Table, target

@target("my_run", tier=1, description="...", inputs=("my_run",), outputs=("my_a", "my_b"))
def my_run(ctx: Context) -> dict[str, Table]:
    inputs = ctx.input("my_run")             # the checked InputSet; InputError if tampered
    ...                                      # inputs.files(".json"), inputs.json(path)
    return {"my_a": table_a, "my_b": table_b}
```

`hcp-repro run --tier 1` checks before running anything that each named folder exists
under the input root and is sealed, and fails a target that returns other tables than
it declared.

## The endpoint

Tier 2 and `record` need an OpenAI-compatible endpoint. `hcp-repro` takes the first base
URL it finds, in this order, and the API key from the same pair in the same place:

1. `HCP_REPRO_BASE_URL` / `HCP_REPRO_API_KEY` in the file given with `--env-file`;
2. `HCP_MODEL_BASE_URL` / `HCP_MODEL_API_KEY` in that file;
3. `HCP_REPRO_BASE_URL` / `HCP_REPRO_API_KEY` in the environment;
4. `HCP_MODEL_BASE_URL` / `HCP_MODEL_API_KEY` in the environment.

The `HCP_MODEL_*` names are the ones an endpoint probe's settings file uses, so the same
file serves both: `hcp-repro --env-file path/to/model-endpoint.env run --tier 2`. The file
holds `KEY=VALUE` lines; blank lines, `#` comments and lines without `=` are skipped, and a
leading `export` and one pair of matching quotes around a value are removed. Other keys
(such as `HCP_MODEL_NAMES`) are ignored. A key is only sent to the base URL it was given
with. `record --upstream URL` uses that URL with the first non-empty key in the same order.
The key and the base URL are never printed or written; `record` prints only which
variable and place the endpoint came from. An `--env-file` that cannot be read exits 2.

## Recording and replaying a model

Cassettes are the input of tier 1. `hcp-repro record` serves an OpenAI-compatible
endpoint on the loopback interface that forwards each call to a real endpoint and
appends it to a cassette; `hcp-repro replay` serves a cassette back:

```sh
HCP_REPRO_API_KEY=... hcp-repro record --upstream https://api.example.org/v1 \
    --cassette runs/agentdojo.cassette.jsonl      # point the harness at the printed URL
hcp-repro --env-file model-endpoint.env record \
    --cassette runs/tau2.cassette.jsonl           # endpoint and key from the file
hcp-repro replay --cassette runs/agentdojo.cassette.jsonl
```

A cassette is JSON lines: a header (`{"format": "hcp-cassette/1", ...}`), then one
entry per call with the model, the request's tools and parameters, a digest and count of
its messages, the status, the response and its usage. The messages themselves are
written only with `--keep-messages`. Each entry written by `record` also has two timing
fields: `started_at`, the UTC time the call was forwarded upstream (RFC 3339 with
milliseconds, e.g. `2026-01-02T03:04:05.678Z`), and `elapsed_ms`, the upstream round
trip measured by the recorder on a monotonic clock (a float). Subtracting `elapsed_ms`
from a run's wall time separates model time from harness and binding time. Both fields
are optional: replay matches on the request digest alone, the fields are not part of it
or of the messages digest, and cassettes recorded without them replay unchanged. API keys and HTTP headers are never written:
headers never reach the recorder, and secret-named fields, `Bearer` tokens and `sk-`
keys in a body are replaced by `[redacted]`. Replay answers each request with the next
unserved response recorded for the same request; a request the cassette does not hold
gets HTTP 404 (`cassette_miss`), and `replay` exits 6 when it served any miss.
`Recorder` and `Replay` (`harness_sdk.repro.cassette`) are ordinary upstreams for
`harness_sdk.adapters.shim.WireShim`, for use in code.

Do not commit cassettes recorded with private prompts or private endpoints.

## Exit status

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | a target or a download failed |
| 2 | usage error (unknown target or dataset, unreadable manifest or `--env-file`, a `--targets` file that fails to load) |
| 3 | no targets are registered for the tier |
| 4 | tier 2 (or `record`) without an endpoint |
| 5 | a download or a cached archive does not match its pinned checksum |
| 6 | `replay` served a request the cassette does not hold |
| 7 | a tier-1 input folder is missing or not sealed, or `seal` refused the folder |
