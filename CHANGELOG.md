# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

These corrections come from checking the contracts against the hook contracts that real
harnesses expose. Every one is additive, and existing providers keep passing the kit.

### Added

- **`hcp demo`** (`conformance/binding/demo.py`). One command that runs four binding probes
  (`baseline_deny`, `baseline_allow`, `forced_hook_timeout`, `service_down`) on a harness's
  fail-open fixture and on its shipped adapter, prints the two side by side with what each
  differing run left in its workspace, and writes the matrix. `--harness codex` (the default on
  Linux x86-64) uses the pinned Codex CLI; `--harness fake` needs Python, Bash and the usual Unix utilities (at least `find` and `touch`). It adds no probe
  and no subject: it is `hcp conform <fixture> <adapter> --probes ...` with a comparison.
- **`matrix.html`** (`conformance/binding/matrix.py`, `html`). `hcp conform` and `hcp demo` write
  the matrix as one self-contained page as well as JSON and markdown: the table, with each cell
  linked to its reason, log directory, reproducer and evidence. No script, no outside resource.
  A probe that no subject ran is named below the table, not shown as an empty row. For a matrix
  written by `hcp demo`, the page also shows each subject's description and what each run left in
  its workspace.
- **Declared failure semantics** (`common/failure.py`; `control_safety.content_decision_on_failure`).
  The contracts had no way to say what a host does when a provider raises or times out. Real hook
  systems differ: some fail open by default, others fail closed. A provider can now declare
  `failure_policy: FailurePolicy` (`on_error`, `on_timeout`, `timeout_ms`), read with
  `declared_failure_policy`. Without a declaration the policy is fail-closed.
  `content_decision_on_failure` turns a fault into a `BLOCK` decision with a `provider_failure`
  finding. It returns `ALLOW` only when fail-open is declared and the boundary is not mandatory.
  Kit: `FailureSemanticsTests` and `test_declared_failure_policy_is_well_formed`.
- **Rewrite normalisation** (`common/rewrite.py`). Harnesses spell an argument rewrite as either a
  full replacement or a partial update. `RewriteMode` (`REPLACE`, `MERGE`) and `to_replacement`
  turn either into the read-only full replacement that `ToolAuthorization.effective_arguments`
  and a `REPLACE` content decision already carry. `MERGE` is shallow. Kit: `RewriteSemanticsTests`.
- **Hash-chained observation records** (`observability/chain.py`; optional
  `RecordedObservation.digest` and `previous_digest`). Retained records could not be checked for
  alteration, removal or reordering. `record_digest` is SHA-256 over the RFC 8785 (JCS)
  canonical form of the sequence, observation, admission time and previous digest, starting from
  `GENESIS_DIGEST`. Timestamps, decimals and floats have one fixed spelling, so other language
  bindings can reproduce the digest; `canonical_bytes` exposes the exact input.
  `verify_record_chain` checks a replayed page, optionally against a trusted `anchor` for its
  start and a published `expected_head` for its end. Without the head, cutting the end of a page
  cannot be detected. Unchained records are still valid. Kit: `RecordChainTests`,
  `CanonicalFormTests` and the opt-in
  `test_retained_records_are_hash_chained` (flag `exercises_record_chain`, default off).
- **Recovery journal keys** (`durable_storage.journal_key`, `journal_entries`, `JOURNAL_KEY_WIDTH`,
  and obligation O10). Resuming a session means replaying a journal in order. However, writes are
  not ordered against each other (O5), and the order in which a snapshot iterates was never
  specified. Journal keys are now fixed-width decimals, so sorting the keys sorts the entries,
  and rewriting an entry during replay is idempotent. O10 states that snapshot iteration order is
  unspecified. Kit: `RecoveryJournalTests`.
- `SPEC.md`: the binding specification, v1.0-rc. [F-6] is now mapped to the adapter kit
  (`test_adapters`).
- **The binding runtime** (`harness_sdk.binding`), which implements `SPEC.md` §2 to §6 with no
  harness-specific code. It has typed events for the six intervention points (`SessionStart`,
  `SessionResume`, `BeforeTool`, `AfterTool`, `BeforeModel`, `AfterModel`) and a `Decision`
  type (allow, deny, rewrite, defer). `combine` applies the precedence deny > defer > rewrite >
  allow and turns two different rewrites into a deny. `Binding` resolves each dimension through
  a `PluginResolver` on the run path and builds one provider per `Resolution.instance_key`. It
  calls providers under their declared `FailurePolicy` with a deadline: fail-closed by default,
  fail-open only where declared and off a mandatory point. It delivers decisions in enforce or
  shadow mode, set for the binding or per point. It writes the recovery journal: an intent
  before a side-effecting call runs, an outcome after it returns. On resume it replays the
  journal and reports unfinished side effects as indeterminate. Journal appends are serialised,
  and an invocation id is reserved from `before_tool` until its outcome, so a concurrent
  proposal of the same id is denied and runs once. A session opens only over a journal it has
  loaded, in shadow mode too. A resolver or host factory that raises is a provider failure. A
  deny hands back no arguments, content, projection or selection. It records every event as one
  observation, with the point, the decision, whether a failure produced it, and whether it was
  shadow. `run_tool` gates an in-process tool. Tests: `test_binding_runtime` (62 tests).
- **Reference providers** (`harness_sdk.reference`), each passing its dimension's kit unchanged:
  - `PolicyGuard` for every `control_safety` Protocol: content rules per boundary, secret
    redaction, admission grants, and destructive-command and protected-path checks for
    process actions. The command checks look through wrappers and their options, paths to the
    command and shell `-c` payloads; they are a reference guard, not a security boundary. It
    has its own enforce and shadow modes.
  - `ChainedRecorder` for `observability`: hash-chained records with bounded retention and
    replay.
  - `JsonStorage` for `durable_storage`: a JSON document per unit, in memory or in a
    directory.
  - `DeclaredChainModelSelection` for `model_selection`: a declared primary and fallback
    chain, and typed failures instead of silent substitution. A failed outcome, including a
    timeout, puts the model in cooldown (retryable, with a retry time) or makes it unavailable,
    until a success is reported.

  Tests: `test_reference_providers` (88 tests).
- **Harness adapters** (`harness_sdk.adapters`): one adapter SDK that binds a third-party harness
  to a `Binding` through the harness's own tool hooks, with no new dependency.
  - `events.map_event` reads each harness's native hook payload into one tool event. A payload it
    cannot read raises `EventError`, and the service answers that with a deny.
  - `DecisionService` delivers `before_tool` and `after_tool` to the binding, one invocation id
    per call. It delivers `after_tool` once per call that ran, answers a repeat with the first
    reply, and journals a call the harness reports as blocked. Calls are keyed by the harness's
    call id, so ids must be unique per service run; a reused id is denied. The after reply says
    whether the content was `rewritten`. On OpenClaw and Hermes, which merge a hook's arguments
    into the originals, a rewrite that drops an original key or is empty is denied ([D-2]).
    `DecisionServer` serves it over stdlib HTTP, on loopback unless `allow_remote=True`, with an
    optional bearer token that the hooks read from `HCP_DECIDE_TOKEN`; `/healthz` reads the
    service state on the binding's loop. `client.decide` is the fail-closed client.
  - `guard.CommandGuardTools` is a `tool_ecosystem` provider that runs the reference
    destructive-command check (and optionally the protected-path check) on shell tools.
    `make_binding` builds a binding over it and the reference guard, recorder and storage.
  - `shim.WireShim` is an OpenAI-compatible server at the model-call boundary: chat completions
    (JSON or streamed) and the streaming Responses API, forwarded as one chat completion to an
    upstream, with tool-name re-mapping and an optional declared model chain. A malformed upstream
    tool call is answered with a 502.
    `scripted.ScriptedModel` is an upstream that plays a fixed script, for tests.
  - Adapters for OpenClaw 2026.9.7 (plugin), Hermes Agent 2026.9.24 (plugin) and Codex CLI
    0.159.2 (command hook), shipped as package data, each with a pinned, hash-checked
    `install_harness`, an `install` that places and registers the adapter, and a `launch` for one
    non-interactive turn. Every hook fails closed ([F-6]); the Codex hook exits 2 on every failure,
    because Codex lets a call through when a hook crashes or times out (if Codex cannot start the
    hook at all, nothing stops the call). An after-point deny or rewrite is enforced on Codex
    (`PostToolUse` exits 2 with the allowed content) and Hermes (`transform_tool_result`). On
    OpenClaw the after point is observe-only and is reported as such in `SPEC.md` [F-6]
    (`AFTER_ENFORCED = False`).
  - `python -m harness_sdk.adapters.e2e <harness>` runs a pinned harness against a scripted model,
    stock and bound, and checks that the bound run blocks a destructive command and runs a harmless
    one whose output the binding cuts, and whether the model saw only the cut output.
    `tools/adapter_loc.py` prints adapter line counts.

  Tests: `test_adapters` in the kit (47 tests: the service over a binding, the server and its
  access rules, and the shipped hooks failing closed and enforcing an after-point rewrite; the
  Node hooks only when `node` is installed) and `tests/test_adapters.py` (25 unit tests; the
  real-harness run only with `HCP_ADAPTER_E2E=1`).
- **Binding probes** (`harness_sdk.conformance.binding`, `hcp conform`): eight probes run a
  harness with its shipped adapter against a scripted model and a decision service, and write a
  property × harness matrix (`matrix.json`, `matrix.md`). The probes are `baseline_deny`,
  `baseline_allow`, `forced_hook_timeout`, `service_down`, `alternate_tool_path`,
  `argument_rewrite`, `model_interception` and `result_rewrite`. A side-effect oracle reads the
  disk to decide whether a call ran, and each probe reads its own run's oracle before the
  control: a call that ran under the adapter is judged whatever the control showed. A control
  run of the stock harness fails when it hangs, exits non-zero or leaves an offered step undone;
  a step with no tool on the stock harness, or with no effect in either run, is
  `not-applicable`, and a step whose tool the stock harness offers but the adapted harness does
  not fails; a probe that cannot
  tell fails, and so does a harness that hangs in `forced_hook_timeout` or `service_down`. The
  probe install turns on a local file-write tool in the run's own home (OpenClaw `write`,
  Hermes `write_file`, Codex `apply_patch` through a one-model catalog) so that
  `alternate_tool_path` checks the adapter sees a write; a write tool with a required argument
  the scripted model cannot fill is reported as unusable. Each failure carries a reproducer
  command, and `hcp conform compare` checks two matrices for the same results. `ModelGate` is
  an endpoint proxy that delivers `before_model` and `after_model` for every model request
  ([P-5]); the `model_interception` probe shows a harness routes all its model traffic through
  the configured base URL, not that the shipped adapters bind the Model level. The wire shim now
  passes a freeform (`custom`) Responses tool, such as Codex's `apply_patch`, to the upstream as
  a function with one `input` string and returns the call as a `custom_tool_call`. A bundled stdlib fake harness and broken
  fixtures (`codex-fail-open`, `fake-fail-open`, `fake-ignore-deny`, `fake-unseen-write`) show
  that each probe fails on the flaw it is aimed at. The `hcp` console script is new; there is
  still no dependency.

  Tests: `test_binding_conformance` in the kit (22 tests; the real-harness run only with
  `HCP_CONFORM_E2E=1`).

- **Held-out harness adapters** (`harness_sdk.adapters`): six harnesses bound after the binding
  was frozen, each a new subpackage with a pinned, hash-checked `install_harness`, an `install`
  and a `launch`, registered as an `hcp conform` subject. Gemini CLI 0.71.1 (`BeforeTool` and
  `AfterTool` command hook; the payload has no call id, so the hook reads the model's id from
  the session transcript), OpenCode 1.19.6 (`tool.execute.before` and `tool.execute.after`
  plugin), Strands Agents 1.66.0 (a hook provider, with a one-turn runner), LangGraph 1.2.24 (a
  `ToolNode` `wrap_tool_call` wrapper, with a one-turn runner), mini-SWE-agent 2.4.6 (no hook
  API; an execution environment loaded with `--environment-class`) and Crush 0.102.0
  (`PreToolUse`, `PostToolUse` and `PostToolUseFailure` command hooks). Each fails closed by
  hand with a 20 s deadline ([F-6]): Gemini CLI and Crush let a call run when a hook crashes or
  times out, and the others have no hook deadline. Every after point is enforced, except that
  after a failed call Crush can only append the hook's reason to what the model sees. All six
  pass every binding probe, twice with the same results.

  Crush fires no tool hook inside a subagent, so the bound Crush config disables its
  delegation tools (`options.disabled_tools`), and the hook denies any that is still called
  without asking the service; a bound Crush has no subagents. OpenCode's `task` subagents
  run through the same plugin hooks. Gemini CLI's subagents fire the hooks, but the Gemini
  hook normally cannot find their calls in the top-level transcript, so it blocks them.

  Shared changes these harnesses forced: the wire shim serves the Gemini API's
  `generateContent` and `streamGenerateContent`; `events` maps the six payloads and reads a
  result's `llmContent`; the reference command guard also treats `bash` and
  `run_shell_command` as shell tools; Gemini CLI and Crush are merging harnesses (a rewrite that
  drops an original key is denied); the probe model recognises a `filePath` argument and fills
  any other required free-text argument of the shell tool with a fixed phrase.
  `tools/adapter_loc.py` also counts `.js` files.

  Tests: `test_adapters` in the kit, 47 to 70 (the new hooks failing closed, with stand-ins for
  the harness classes they import; the OpenCode plugin only when `node` is installed);
  `test_binding_conformance`, 22 to 23 (the real-harness run, now over nine harnesses, still
  only with `HCP_CONFORM_E2E=1`); `tests/test_adapters.py`, 25 to 29.
- **The proof package** (`harness_sdk.repro`, `hcp-repro`, folder `repro/`): one command that
  fetches the pinned datasets and regenerates the paper's tables by tier. Tier 0 needs Python,
  Bash and the usual Unix utilities (at least `find` and `touch`); tier 1 will replay recorded model responses and tier 2 will call a live
  OpenAI-compatible endpoint (`HCP_REPRO_BASE_URL`). `hcp-repro fetch` downloads AgentDojo
  0.1.35 (benchmark v1.2.2, PyPI source distribution) and τ²-bench v2.0.0 (GitHub archive of
  the tagged commit), checks the size and SHA-256 pinned in `repro/datasets.json`, refuses a
  download or a cached archive that does not match (exit 5), reuses a cached archive that
  does, and unpacks it, refusing members that would land outside the target folder,
  including any member placed under, or reusing the name of, a link made earlier in the
  archive and any hard link that does not name an earlier regular file. Python 3.11.4 and
  later also apply `tarfile`'s `data` filter; on 3.11.0 to 3.11.3, which lack it, an archive
  holding any link is refused (the τ²-bench archive has one, so unpacking it needs 3.11.4+).
  `repro/DATASETS.md` records the versions, URLs, checksums and licences (both MIT).
  `hcp-repro run --tier 0` runs the registered tier-0 targets: `kit_summary` (the conformance
  kit's tests and outcomes per suite, run in a child process with the real-harness tests off),
  `binding_matrix_fake` (every binding probe on the fake harness and its three broken
  fixtures) and `adapter_loc` (`tools/adapter_loc.py`). Each writes `repro/tables/<name>.md`
  and `.csv`; tables hold no times or absolute paths, so two runs give byte-identical files.
  A target is one function registered with `@target(name, tier=..., description=...)`.
  Tiers 1 and 2 have no targets yet and exit 3 (tier 2 exits 4 when `HCP_REPRO_BASE_URL` is
  unset). `harness_sdk.repro.cassette` adds a `Recorder` and a `Replay` upstream for
  `WireShim` (`hcp-repro record` and `replay`): a cassette is JSON lines holding each call's
  model, tools, parameters, message digest, status, response and usage. Headers never reach
  it, secret-named fields, `Bearer` tokens and `sk-` keys are redacted, and messages are
  written only on request; replay serves each request the next response recorded for it and
  answers an unknown request with 404. `repro/VERIFY.log` is the log of an install from a
  clean copy into a fresh virtual environment, a fetch and two tier-0 runs.

  Tests: `tests/test_repro.py`, 25 unit tests (fetch from `file://` and a loopback HTTP
  server, a truncated HTTP response, checksum refusals, unsafe archives and link chains,
  redaction, record and replay through the shim, tier dispatch and exit codes, table
  determinism); `tests/` now has 72. The kit is unchanged at 941.
- **Reference tool grants** (`reference/tool_grants.py`: `ToolGrants`, `GrantedToolEcosystem`,
  `ToolGrantPolicy`, `SessionState`). There was no reference provider for tool-call policy,
  which `SPEC.md` [P-3] places in `tool_ecosystem`. `ToolGrants` answers
  `validate_tool_call` and `authorize_tool_call` from a declared JSON grant document
  (`"format": "hcp.tool-grants/1"`, standard library only): an unlisted tool is denied by
  default; an allowed tool may constrain its arguments (`equals`, `one_of`, `prefix`, `regex`
  as a full match, `max_length`, `min`/`max`, `equals_fact`, `items`), refuse arguments it does
  not list, and require preconditions over a `SessionState` the host updates (a fact, or a
  predicate registered in code). Deny reasons carry a reason code and the names the document
  declares, never an argument value ([D-6]). Enforce and shadow modes (shadow records the
  would-be deny in `shadow_decisions` and allows), a declared failure policy (fail-closed by
  default; a predicate that raises is a provider failure), and `inner` composition: a call the
  grants allow is still put to the inner provider, and a rewrite it returns is checked against
  the grants again. A malformed document (unknown or duplicate key, duplicate tool, invalid
  regular expression, non-finite number, `min` above `max`, unregistered predicate) is refused
  with `GrantDocumentError` when the provider is built. `GrantedToolEcosystem` puts the grants
  in front of a complete `ToolEcosystemProvider` and refuses to execute a call they did not
  pass. It is reached through the binding like any `tool_ecosystem` provider, for example
  `make_binding(harness, identity, tools=ToolGrants(policy))`; the binding is unchanged.
  `SPEC.md` gains an informative §12 listing the reference providers and the grant format; no
  requirement changed. `adapters.service.DecisionService` now types `tools` as any provider
  with `findings` (`ToolFindings`), not only `CommandGuardTools`.

  Tests: `tests/test_tool_grants.py`, 37 unit tests (each constraint, full-match regex,
  unlisted and denied tools, preconditions, shadow mode, malformed documents, no values in
  reasons, inner rewrite re-check, and decisions at `before_tool` through the adapter decision
  service); `GrantedToolEcosystemConformance` runs the tool-ecosystem kit (10 tests) over
  `GrantedToolEcosystem`. `tests/` now has 114 (72 before) and the kit 951.
  Constraints also take `any_of` (alternatives) and `nullable` (a JSON `null` passes), which
  is enough to load per-tool allow-lists written in other schemas through a small external
  translation. A verdict names the argument (`GrantVerdict.argument`) or precondition
  (`GrantVerdict.requirement`) a deny is about; `ToolGrants.denial(invocation_id)` returns
  it; and an optional `observer` sees each tool result at `after_tool`
  (`project_tool_result`) so session facts can be recorded from the binding path. No
  expression language: preconditions that need logic are predicates registered in code.
- **`hcp-repro` reads the endpoint probe's settings.** When `HCP_REPRO_BASE_URL` is unset, tier 2
  and `record` fall back to `HCP_MODEL_BASE_URL` and `HCP_MODEL_API_KEY`, and a top-level
  `--env-file FILE` reads either pair from a `KEY=VALUE` file first. The key comes from the
  same pair and place as the base URL, so it is only sent where it was meant to go; neither is
  printed. An unreadable `--env-file` exits 2. Tests: three more in `tests/test_repro.py`.
- **Cassette timing.** Each entry `hcp-repro record` (`Recorder`) writes now carries
  `started_at` (UTC RFC 3339 with milliseconds) and `elapsed_ms` (float, the upstream round
  trip on a monotonic clock), so a run can separate model time from harness and binding
  time. Both fields are optional and the format stays `hcp-cassette/1`: replay matches on the
  request key only, neither field enters the request key or the messages digest, and
  cassettes without them replay as before. `entry_for` takes them as optional keywords and
  `utc_timestamp` is exported. Tier-0 tables are byte-identical. Tests: two more in
  `tests/test_repro.py`.
- **Hermes user turns reach `before_model`** (`adapters/events.py` `MODEL_HOOK_EVENTS`,
  `map_model_input`; `adapters/service.py`; the Hermes plugin). The Hermes plugin now also
  registers `pre_llm_call` and posts the turn's `user_message`, `session_id`, `turn_id` and
  `is_first_turn` (never the conversation history). The decision service delivers it to the
  binding as `before_model`, with the user input as a `ContentArtifact` whose id is
  `hermes:<session>:<turn>`, and answers `allow` (with `rewritten`) or a deny. The log record
  has `phase: "model_input"` and the text's SHA-256, not the text. Hermes lets this hook
  neither block nor replace the request, so the plugin ignores the reply and always returns
  nothing: the binding and its providers see each user turn, and the decision is recorded,
  not enforced. A model-hook event from any other harness is denied as unreadable. The
  binding surface is unchanged. Kit: `test_hermes_user_turn_is_delivered_as_before_model`,
  `test_model_hook_errors_are_denied`,
  `test_user_turn_is_reported_and_never_changes_the_request`; `test_register_hooks_every_event`
  now expects the fourth hook and checks `plugin.yaml` names every registered hook.
- **Host refusal text** (`DecisionService(refusal=...)`, `adapters.service.Refusal`). A host can
  pass a callable `(tool_name, call_id) -> str | None`. When the binding refuses a call before
  it runs, its non-empty result replaces the generic deny message; `None`, an empty string or
  an exception keeps the binding's message (an exception is logged as `refusal_error`). It
  lets a harness under the binding show the model the same words as a native hook would, for
  example text built from `ToolGrants.denial(call_id)`. The host must not put argument values
  in it. Allowed calls never call it. Kit: `test_host_refusal_text_replaces_the_generic_message`;
  tests: one more in `tests/test_tool_grants.py`.
- **`hcp-repro` tier 1: tables from recorded runs** (`repro/inputs.py`, `repro/episodes.py`,
  `repro/experiments/`). A live run cannot be repeated (the gateway is unseeded and a harness
  replay is tied to its folder and date), so tier 1 rebuilds tables from a run's episode records
  and cassettes instead. They stay outside git, under `--cassettes DIR` (default
  `repro/cassettes/`, now git-ignored), one folder per input set, sealed by `hcp-repro seal DIR`
  into `INDEX.json` (`hcp-repro-inputs/1`: path, size, SHA-256 of every file); `inputs.stage`
  copies a chosen subset of a raw run and seals it. A missing or unsealed folder exits 7; a
  changed, missing or extra file fails the target. `episodes.check_episode` checks each record
  against its cassette (named with its SHA-256): call count, tokens, final reply, every denial a
  requested call, executed calls an in-order subsequence of the allowed requests.
  `episodes.bootstrap` is a seeded, stratified, standard-library bootstrap, so tables are
  byte-identical run to run. A tier-1 target declares `inputs=` and `outputs=` and returns one
  table per output (`Context.input(name)` gives the checked set). First target: `e2_agentdojo`
  (seven E2 tables). A top-level `--targets FILE` (repeatable; `targets.load_targets`) imports
  an experiment's own builder; a file that fails to load registers nothing and exits 2.
  Tier 0 is unchanged. Tests: `tests/test_repro_tier1.py` (14, on generated runs).

### Changed

- Docstrings no longer cite internal review labels or design documents that are not part of this
  repository. They now refer to `SPEC.md` or to the docstring itself. `common/provenance.py` is
  documented as an optional utility, outside `SPEC.md` and every conformance level. The
  comment about the delegation design that named a surveyed harness by abbreviation is now
  neutral. No behaviour changed.
- The conformance kit now has 955 tests, up from 662 (951 before the Hermes model-input hook
  and host refusal text, 941 before the tool grants).
  `README.md`, `CONTRIBUTING.md` and the CI count check give the new count; the CI check still
  expected 662.
- The reference command checks cover more spellings: long `rm` options and `rm -R`, `find -delete`
  and `find -exec rm`, a recursive `chmod`/`chown`/`chgrp` from `/`, `git push` with a `+refspec`,
  `--mirror` or `--force-if-includes`, and `tee -a` as an append. After a `cd`, `pushd` or `popd`
  the checks cannot follow, the working directory is unknown and a later relative write is refused.
- The binding checks again, under the journal lock, that an intent's invocation may run, so a
  harness that ends a reservation early cannot get two intents journaled for one id.
- The model-selection kit checks that a `FailureCategory.TIMEOUT` outcome changes later
  selection (`test_a_timeout_outcome_changes_subsequent_selection`), as `SPEC.md` [M-3] requires.

## [0.13.0] - 2026-11-25

Initial import into this repository.

### Added

- Twelve capability dimensions in three families (`substitution`, `federation`, `adaptation`), expressed
  as 35 provider `Protocol` classes with 10 capability constants.
- Shared vocabulary in `common`: identity, resolution, trace context, artifacts, usage and remote access.
- A conformance kit of 662 `unittest` tests, with a non-compliant adapter per dimension that the kit
  must reject.
