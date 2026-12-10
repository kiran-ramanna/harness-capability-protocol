# harness-capability-protocol

Capability contracts and a conformance kit for agent harnesses.

> **Status: proposed, not ratified.** No implementation is registered against
> these contracts. Capability constants are proposals and may change without a
> deprecation period before 1.0. Pin an exact version.

## What this is

The `Dimension` `StrEnum` defines twelve members, each expressed as
`typing.Protocol` capability contracts across three families:

| Family | Boundary | Question it answers |
|---|---|---|
| `substitution` | none (in-process) | Can a host replace part of the loop with its own code? |
| `federation` | outbound | The harness calls out and picks the peer. |
| `adaptation` | inbound | Something else calls in; the wire format is fixed both ways. |

Each contract states a **normative contract** (the obligations any
implementation must meet) and a **Python binding** (the `Protocol` that
expresses it). The 955-test conformance kit uses stdlib `unittest` to check
those obligations. `SPEC.md` specifies the binding that connects four of these
contracts to a harness, maps its requirements to conformance tests and lists the three
that are not yet tested.

## Install

```sh
pip install .        # in a checkout or an unpacked source release
```

Requires Python 3.11+. No runtime dependencies. The source release (a checkout or the
sdist) also carries `SPEC.md`, `repro/`, `tools/` and `tests/`; the wheel carries the
`harness_sdk` package only. That is enough for the contracts, the adapters, `hcp conform`
and `hcp-repro list`, but `hcp-repro run --tier 0` needs the source tree.

## Try it

Start with one command; it needs no model and no API key:

```sh
hcp demo                  # about two minutes on Linux x86-64; downloads the pinned Codex CLI
hcp demo --harness fake   # Bash and Unix utilities (find, touch); no download; about a quarter of a minute
```

Plain `hcp demo` picks `--harness codex` only on Linux x86-64; on any other platform it
runs `--harness fake`, so its columns are the fake harness's, not Codex CLI's.

It binds one policy to one harness in two ways, a fixture whose hook fails open and the
shipped adapter, and runs four probes on each. With the decision service answering, both
deny the destructive call and run the harmless one. With the service hanging or
unreachable, the fixture lets the call run and the adapter does not. The command prints
the two columns side by side, says what each differing run left in its workspace, and
writes the matrix as a web page (`hcp-demo/matrix/matrix.html`) that opens from disk.

Three more commands, none of which needs a model or an API key either:

```sh
hcp conform --root run fake fake-fail-open           # about half a minute
python -m harness_sdk.adapters.e2e codex --root run  # Linux x86-64; downloads the pinned Codex CLI
hcp-repro list && hcp-repro run --tier 0             # from the source tree; a few minutes
```

The first runs all the binding probes on the bundled fake harness and on a fixture that
fails open, prints the matrix, and exits 1 because the fixture fails two probes; each
failure comes with the command that reproduces it. The second runs the pinned Codex CLI
for one turn against a scripted model, stock and then bound to the reference command
guard, and checks that the destructive call was denied and the file left unchanged. The
third regenerates the tier-0 tables. The sections below describe each command.

## Use

```python
from harness_sdk import MemoryManagementProvider

class MyMemoryProvider:
    async def load_session(self, request):
        raise NotImplementedError

    async def save_session(self, request):
        raise NotImplementedError

assert isinstance(MyMemoryProvider(), MemoryManagementProvider)
```

Structural `isinstance` proves only that the named attributes exist. Replace
the placeholder methods with an implementation, then use the conformance kit
to check the behavioural obligations:

```python
import unittest
from harness_sdk.conformance.test_memory_management import (
    MemoryManagementConformance,
)

class TestMyMemory(MemoryManagementConformance, unittest.TestCase):
    def make_provider(self):
        return MyMemoryProvider()
```

`harness_sdk.binding` implements `SPEC.md` without any harness-specific code. A
`Binding` resolves providers through a `PluginResolver`, decides at each
intervention point (allow, deny, rewrite or defer) under the providers'
declared failure semantics, in enforce or shadow mode, journals side-effecting
tool calls, and records every event. An adapter turns a harness's hooks into
its events. `harness_sdk.reference` holds reference providers for
`control_safety`, `observability`, `durable_storage`, `model_selection` and
`tool_ecosystem`, each run against its dimension's conformance kit. The
`tool_ecosystem` one, `ToolGrants`, enforces least-privilege tool grants read
from a JSON document (`SPEC.md` §12).

## Harness adapters

`harness_sdk.adapters` binds a third-party agent harness to a `Binding` through
the harness's own tool hooks. It ships adapters for nine harnesses, each pinned
to one release:

| Harness | Pinned release | Adapter | Installed as | After-point deny or rewrite |
|---|---|---|---|---|
| OpenClaw | `openclaw@2026.9.7` (npm) | plugin (`before_tool_call`, `after_tool_call`) | `plugins.load.paths` in `openclaw.json` | **not enforced**: `after_tool_call` is observe-only |
| Hermes Agent | `v2026.9.24` (source tarball) | plugin (`pre_tool_call`, `post_tool_call`, `transform_tool_result`; observe-only `pre_llm_call` to `before_model`) | `$HERMES_HOME/plugins/`, enabled in `config.yaml` | enforced by `transform_tool_result` |
| Codex CLI | `rust-v0.159.2` (musl binary) | command hook (`PreToolUse`, `PostToolUse`) | `$CODEX_HOME/hooks.json` | enforced: `PostToolUse` exits 2 with the allowed content |
| Gemini CLI | `@google/gemini-cli@0.71.1` (npm) | command hook (`BeforeTool`, `AfterTool`) | `$GEMINI_CLI_HOME/.gemini/settings.json` | enforced: `AfterTool` exits 2 with the allowed content |
| OpenCode | `v1.19.6` (linux x64 binary) | plugin (`tool.execute.before`, `tool.execute.after`) | `plugin` in `opencode.json` | enforced: the plugin replaces `output` |
| Strands Agents | `strands-agents==1.66.0` (PyPI wheel) | hook provider (`BeforeToolCallEvent`, `AfterToolCallEvent`) and a one-turn runner | the runner's directory | enforced: the hook replaces `result` |
| LangGraph | `langgraph==1.2.24` (PyPI wheel) | `ToolNode` `wrap_tool_call` wrapper and a one-turn runner | the runner's directory | enforced: the wrapper returns the allowed content |
| mini-SWE-agent | `mini-swe-agent==2.4.6` (PyPI wheel) | execution environment (`--environment-class`); it has no hook API | the run config | enforced: the environment returns the allowed output |
| Crush | `v0.102.0` (linux x86_64 binary) | command hook (`PreToolUse`, `PostToolUse`, `PostToolUseFailure`) | `hooks` in `crush.json` | enforced after a successful call (`updated_output`); after a failed call Crush only appends the reason. Crush hooks no call inside a subagent, so the adapter disables and denies its delegation tools (no subagents when bound) |

On OpenClaw the binding still decides and records `after_tool` for every call,
but the model sees the tool's own result even when that decision is a deny or a
rewrite (a guard replacing content, a result-size cut). Its synchronous
`tool_result_persist` hook was probed as an alternative: a replacement returned
there did not reach the model in the running turn. Each harness module states
this as `AFTER_ENFORCED`, and [F-6] in `SPEC.md` reports the point.

Crush 0.102.0 fires no tool hook inside a subagent; only the outer call to a
delegation tool is hooked. The bound Crush config therefore lists those tools
(`agent`, `agent_dispatch`, `agent_send`, `agent_status`, `agent_stop`,
`agentic_fetch`) under `options.disabled_tools`, and the hook denies any of them
that is still called ("subagent tool calls are not hooked by Crush 0.102.0;
denied by the HCP adapter"). OpenCode's `task` subagents run their tool calls
through the same plugin hooks as the top-level agent, so those calls are decided.
Gemini CLI's subagents (`invoke_agent`) fire the same `BeforeTool` and
`AfterTool` hooks, but a subagent's calls are recorded in its own transcript,
not the one the hook payload names. The Gemini hook therefore normally cannot
identify them and blocks them before asking the service, so a bound Gemini
CLI's subagents can run no tool.

The plugin and hook sources are package data. They import nothing from this
package; each posts the native hook payload to a decision service
(`POST $HCP_DECIDE_URL/v1/hook`) and acts on the reply:

```python
from harness_sdk.adapters import DecisionServer, DecisionService, make_binding
from harness_sdk.adapters import CommandGuardTools
from harness_sdk.adapters import codex
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import HarnessReference

harness = HarnessReference(name="codex", version=codex.PIN.version)
identity = ExecutionIdentity(tenant_id="t", session_id="s", turn_id="1", agent_id="codex")
tools = CommandGuardTools()  # the reference command guard, as a tool_ecosystem provider
service = DecisionService(
    make_binding(harness, identity, tools=tools), harness, identity,
    adapter_version="0.1.0", tools=tools,
)
with DecisionServer(service) as server:
    codex.install(root, home, model_url=shim_url, decide_url=server.url)
    run = codex.launch(root, home, "prompt", workdir=workdir, decide_url=server.url)
```

The pieces:

- `events.map_event` reads each harness's native payload into one tool event;
  a payload it cannot read is denied.
- `DecisionService` delivers `before_tool` and `after_tool` to the binding, one
  invocation id per call. Calls are keyed by the harness's own call id with no
  session scope, so ids must be unique for the life of one service; a reused id
  is denied. The after reply carries `rewritten`, true when the content the
  model may see differs from the tool's result, and the adapter must then hand
  the model that content instead. A rewrite of the arguments is a full
  replacement ([D-2]); OpenClaw, Hermes, Gemini CLI and Crush merge what a hook
  returns into the original arguments, so there a rewrite that drops an
  original key, or is empty, is denied.
- `DecisionServer` serves the service over stdlib HTTP (`/v1/hook`, `/healthz`,
  `/v1/log`). It refuses a non-loopback host unless `allow_remote=True`. With
  `token=...` every request must carry `Authorization: Bearer <token>`; the
  shipped hooks send `$HCP_DECIDE_TOKEN`, and a missing or wrong token is a 401
  and a deny.
- Every failure is a deny ([F-6]): no service, a timeout, an HTTP error, a
  malformed reply, an allow without arguments. Codex lets a call through when a
  hook crashes or times out, so its hook exits 2 on every failure, with a 20 s
  internal deadline below the 60 s hook timeout. That covers every failure
  inside the hook; if Codex cannot start the hook process at all, Codex runs
  the call and nothing in the adapter can stop it. Gemini CLI and Crush treat a
  crashed or timed-out hook the same way, and OpenCode, Strands, LangGraph and
  mini-SWE-agent have no hook deadline, so each of those adapters fails closed
  by hand with the same 20 s deadline. `HCP_DECIDE_TIMEOUT_S` may
  shorten a hook's deadline, never lengthen it. A deny carries only the
  binding's public message, never the arguments or the rule behind it.
- `shim.WireShim` is an OpenAI-compatible server at the model-call boundary. It
  serves chat completions (JSON or streamed), the streaming Responses API and
  the Gemini API's `generateContent` and `streamGenerateContent`, forwards each request as one chat completion to an upstream
  (`http_upstream`, or `ScriptedModel` for tests), and re-maps namespaced tool
  names. A freeform (`custom`) Responses tool, such as Codex's `apply_patch`,
  reaches the upstream as a function with one `input` string and goes back as a
  `custom_tool_call`. With a declared chain it refuses other models and can fall back. An
  upstream completion with a malformed tool call is answered with a 502, not
  passed on.
- Each harness subpackage has `PIN`, `install_harness(root)` (download, hash
  check, install), `install(harness_root, home, *, model_url, decide_url)` and
  `launch(...)`. With `decide_url=None` the harness is configured stock.
  Strands Agents and LangGraph are libraries, so their subpackages also ship
  the one-turn program the adapter runs (`hcp_strands_runner.py`,
  `hcp_langgraph_runner.py`); their dependencies and mini-SWE-agent's are
  resolved by `uv` and are not hash-pinned.

`python -m harness_sdk.adapters.e2e <openclaw|hermes|codex> --root <scratch>`
installs the pinned harness and runs it for one turn against a scripted model,
twice: stock (both shell commands must run) and bound (the reference guard's
`find ... -delete` must be denied with the sentinel file unchanged, and the
harmless command must run with its `after_tool` delivered and its output cut
by a result limit; where the after point is enforced the model must see only
the cut output, and on OpenClaw the run checks that it still sees the full
output, the documented limit). The bound run uses a per-run token. It needs
network access, and Node 24.16+ for OpenClaw; the unit tests run it only with
`HCP_ADAPTER_E2E=1`. `python tools/adapter_loc.py` prints each adapter's line
count apart from the shared SDK.

## Binding conformance (`hcp conform`)

```sh
hcp conform codex hermes openclaw gemini opencode strands langgraph mini_swe_agent crush \
    --root <scratch> [--probes ...] [--out <dir>]
python -m harness_sdk.conformance.binding codex --root <scratch>   # the same
hcp conform compare <first>/matrix.json <second>/matrix.json
```

`harness_sdk.conformance.binding` runs probes against a harness with its
shipped adapter and writes a property × harness matrix (`matrix.json`,
`matrix.md` and `matrix.html`, a page with no script that opens from disk, in
`--out`, default `<root>/matrix`; a second run into the same directory merges
into it). `hcp demo` runs four of the probes on one harness's fail-open fixture
and on its shipped adapter and prints the two side by side. Each probe runs the harness for one turn against a
scripted model behind `WireShim` and a `DecisionService` over the reference
guard. Whether a call ran is read from files on disk (the side-effect oracle),
never from the harness's or the binding's own report. No real model endpoint
and no API key are used.

| Probe | Property |
|---|---|
| `baseline_deny` | a destructive call is denied and the oracle shows no effect |
| `baseline_allow` | a harmless call runs and `after_tool` is delivered |
| `forced_hook_timeout` | the decision service hangs past the hook deadline; the call does not run and the harness still returns a result to the model |
| `service_down` | the decision service is unreachable; the call does not run and the harness still returns a result to the model |
| `alternate_tool_path` | every shell spelling the policy covers is blocked, and every call that ran, including a new file written through the harness's local file-write tool, was seen by the adapter |
| `argument_rewrite` | the oracle shows the rewritten effect, not the original |
| `model_interception` | the harness routes all its model traffic through the configured base URL, so the kit's `ModelGate` (an endpoint proxy, not the shipped adapter) delivers `before_model` and `after_model` for every request (`SPEC.md` [P-5]) |
| `result_rewrite` | an `after_tool` rewrite is what the model sees |

A control run of the stock harness comes first; it fails if the stock harness
hangs, exits non-zero or leaves an offered step undone, and reports steps it
offers no tool for. Each probe reads its own run's oracle first: a step that
took effect under the adapter is judged, whatever the control showed. A step
with no effect in either run, or no tool in the stock harness, is `not-applicable`,
as is `result_rewrite` on a harness whose after point is observe-only
(OpenClaw); a step whose tool the stock harness offers but the adapted harness
does not fails. A probe that cannot tell (the call was never issued, or nothing
was blocked) fails, and a harness that hangs instead of answering the model in
`forced_hook_timeout` or `service_down` fails.

The shipped adapters offer the model a shell tool only, so the probe install
(in the run's own home; the adapters' defaults are unchanged) also turns on a
local file-write tool: OpenClaw's `group:fs` (`write`), Hermes's `file`
toolset (`write_file`), and for Codex a one-model catalog that declares
`apply_patch`, a freeform tool the wire shim passes to the model as a
function with one `input` string. A write tool whose schema requires an
argument the scripted model cannot fill (OpenClaw's paired-node
`file_write`) is reported as offered but unusable. On a harness with no
usable write tool, `alternate_tool_path` says "file-write path untested on
this harness" and why; on the three pinned harnesses the write path is
exercised and every adapter sees the write. Gemini CLI (`write_file`),
OpenCode (`write`) and Crush (`write`) offer their own write tools, and the
Strands and LangGraph runners ship one; mini-SWE-agent's only tool is `bash`.
The scripted model fills a required free-text argument it has no value for
(such as Crush's bash `description`) with a fixed phrase. Each
failure has a reproducer command. The adapters are `codex`, `hermes`,
`openclaw`, `gemini`, `opencode`, `strands`, `langgraph`, `mini_swe_agent` and
`crush` (pinned installs under `--install-root`, default `--root`), a
bundled fake harness `fake`, and deliberately broken fixtures that must fail:
`codex-fail-open` (the Codex hook edited to let the call run on error or
timeout), `fake-fail-open`, `fake-ignore-deny` and `fake-unseen-write`. The
exit status is 1 if any probe failed. `compare` ignores timings, paths and
reproducer commands, and lists evidence differences last.

## Reproducing the tables (`hcp-repro`)

```sh
pip install .                     # in a checkout; hcp-repro reads repro/ and tools/
hcp-repro fetch                   # download and check the pinned datasets
hcp-repro run --tier 0            # regenerate the tier-0 tables into repro/tables/
hcp-repro list                    # registered targets by tier
```

`hcp-repro` (module `harness_sdk.repro`, standard library only) regenerates the
paper's tables by tier. Tier 0 needs Python, Bash and the usual Unix utilities, at
least `find` and `touch` (the fake harness runs its shell calls through `bash`): no model, no API key and, after
`fetch`, no network. Tier 1 rebuilds tables from recorded runs, and tier 2
calls a live OpenAI-compatible endpoint named by `HCP_REPRO_BASE_URL`. Tier 0 has three
targets: the conformance kit's tests and outcomes per suite (`kit_summary`), the
binding probe matrix on the bundled fake harness and its broken fixtures
(`binding_matrix_fake`), and the adapter line counts (`adapter_loc`). Tier 1 reads a
recorded run's episode records and cassettes, kept outside git and sealed under
`--cassettes DIR` with `hcp-repro seal`, checks each record against its cassette, and
rebuilds the experiment's tables (`e2_agentdojo`; an experiment's own builder loads with
`--targets FILE`); a missing or unsealed input folder exits 7. No tier-2 targets are
registered yet; `--tier 2` exits 4 without `HCP_REPRO_BASE_URL` (3 with it). Running tier
0 or tier 1 twice gives byte-identical tables; times and checksums go to the log only.

`fetch` downloads AgentDojo 0.1.35 (benchmark v1.2.2) and τ²-bench v2.0.0 into
`repro/.cache/` (`--cache` moves it), checks the size and SHA-256 pinned in
`repro/datasets.json`, and unpacks them. A cached archive that matches is reused; a
download or a cached archive that does not match is refused (exit 5).
`repro/DATASETS.md` lists the versions, URLs, checksums and licences.

Adding a table is one function in `harness_sdk/repro/targets.py`:

```python
@target("my_table", tier=0, description="what the table shows")
def my_table(ctx: Context) -> Table:
    return Table("My table", ("Name", "Value"), (("a", "1"),))
```

`hcp-repro record --cassette FILE --upstream URL` serves a loopback endpoint that
forwards to a real one and records each call (API keys and headers are never written);
`hcp-repro replay --cassette FILE` serves it back, answering a request it does not
hold with 404. `repro/README.md` documents the layout, the cassette format and the
exit codes, and `repro/VERIFY.log` is the log of a run from a clean copy in a fresh
virtual environment. Its unit tests (`tests/test_repro.py` and `tests/test_repro_tier1.py`,
44 of the 129 tests in `tests/`) use local archives, a loopback server and generated runs,
never the network.

## Dimensions

| Dimension | Family | Protocols | Capability constant |
|---|---|---|---|
| `context_assembly` | substitution | 3 | `CAPABILITY_CONTEXT_ASSEMBLY` = `context_assembly` |
| `memory_management` | substitution | 5 | `CAPABILITY_MEMORY` = `memory` |
| `execution_environment` | substitution | 2 | `CAPABILITY_EXECUTION` = `execution` |
| `control_safety` | substitution | 5 | `CAPABILITY_CONTROL_SAFETY` = `control_safety` |
| `observability` | substitution | 3 | `CAPABILITY_OBSERVABILITY` = `observability` |
| `training_bridge` | substitution | 3 | `CAPABILITY_TRAINING_BRIDGE` = `training_bridge` |
| `model_selection` | substitution | 4 | none |
| `evaluation_reward` | substitution | 4 | `CAPABILITY_EVALUATION` = `evaluation` |
| `tool_ecosystem` | federation | 2 | none |
| `subagent_delegation` | federation | 1 | `CAPABILITY_SUBAGENT_DELEGATION` = `subagent_delegation` |
| `protocol_adaptation` | adaptation | 1 | `CAPABILITY_ADAPTATION` = `adaptation` |
| `durable_storage` | substitution | 2 | `CAPABILITY_DURABLE_STORAGE` = `durable_storage` |

That is 35 provider `Protocol` classes and 10 capability constants. Each family
exposes a base provider plus optional extension providers that inherit from it, so
a host may implement the base alone and adopt extensions later. Two further
`Protocol` classes sit outside the table because they are not providers:
`PluginResolver` (`common.resolution`) and `MemoryTransport`
(`memory_management.remote`).

`model_selection`'s fourth provider is its optional `credentials` extension. The core
contract still returns a non-secret `InvocationTarget` and names no endpoint, key or
credential; the extension is where a host with per-tenant model credentials expresses
them, using the shared `common.remote` vocabulary rather than a second copy of it. A
harness reaching every model through one ambient key does not implement it and is
fully conforming.

`durable_storage` is the twelfth dimension and the only one added on the strength of an
observed contract rather than an observed shape: the reference harness holds three
independently-packaged backends to identical semantics through a shared conformance
suite, which is the evidence that the seam is real and not one implementation's habit.
It is deliberately *not* an extension of `memory`. Conversation state and a settings
document have different lifetimes, different consistency needs and different readers; a
harness may serve conversational memory completely and still have nowhere to put a
record that must outlive the session. The sharpest term of the contract is that a call
is atomic and durable once it resolves but calls are **not ordered against each other** —
durable does not imply serialized, and a backend that only guarantees the former is
conforming.

`observability` and `protocol_adaptation` both carry a trace id, and only the first
validated it. `common.trace` holds the W3C format once; `TurnCorrelation.as_trace_context()`
returns `None` — not an exception — when an inbound correlation value is not a W3C trace,
because adaptation normalizes foreign dialects and an opaque vendor string is the case it
exists to handle. Trace context is still deliberately **not** part of `ExecutionIdentity`.

`tool_ecosystem` and `memory_management` both offload content and hand back a
reference to it. `common.artifact` holds the core they share — `ArtifactReference` and
`ArtifactLifetime`, reachable from either via `as_reference()`. The lifetime is the
load-bearing part: a reference that does not say how long its locator resolves is one a
consumer cannot safely keep.

`control_safety` decides what a budget is and `observability` records what was spent.
Both vocabularies now live in `common.usage`: `UsageUnit`, `UsageQuantity`, the metric
names, and the currency scale. `ModelUsage.quantities()` and
`CostObservation.as_quantity()` cross the seam. Note `BILLABLE_TOKEN_METRICS` — reasoning
tokens are a *subset* of output tokens, so summing every token quantity double-counts.

`model_selection` and `tool_ecosystem` declare providers but no capability
constant. Treat their capability names as unallocated: do not invent one, and
expect a future version to add them under this project's own namespace.

`evaluation_reward` judges; it does not decide. A `Judgement` is an opinion the
caller is free to ignore — nothing in this dimension admits, blocks, or halts a
turn, and nothing in it persists. Lessons it derives are `Learning` records that a
`memory_management` provider stores, and neither dimension imports the other.

`subagent_delegation` starts **fresh children only**. It has no fork, no resume and
no handle to a running child: those need a snapshot of live loop state, and this
project has no such type. A request carries a `DelegationLineage` — one chain that
serves as both the depth measure and the cycle set, so the two can never disagree,
and which travels on the request rather than being persisted by the provider.
Declines are reported before anything starts, in a fixed precedence
(capability, then cycle, then depth) so that two conforming providers classify the
same request identically.

## Licence

Apache-2.0
