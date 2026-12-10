# Conformance kit

This directory contains reusable conformance mixins, compliant reference
adapters, and deliberately non-compliant fixtures for capability contracts.

## Conventions

1. A conformance mixin is a plain class. It **must not** inherit
   `unittest.TestCase`; otherwise discovery can instantiate the unbound mixin.
   For static checking, mixins inherit `base._ConformanceMixinBase`, which is
   `unittest.TestCase` only under `TYPE_CHECKING` and `object` at runtime.
2. An executable case inherits `(DimensionConformance, unittest.TestCase)` and
   supplies `make_provider()` plus any adapter-specific fixture hooks.
3. `make_provider()` returns a fresh adapter so one test cannot leak state into
   another.
4. Every fixture ships a compliant adapter and a deliberately non-compliant
   adapter. The bad adapter must be run and observed failing before the fixture
   is trusted.
5. Behavioral checks are required. `isinstance(provider, Protocol)` alone is
   insufficient because a `@runtime_checkable` Protocol checks attribute
   presence, not method signatures or behavior.
6. Derive behavioral checks from observable contract obligations. Not every
   dimension has a provider Protocol; `evaluation_reward.py` deliberately has
   none.

`base.py` provides `ProviderConformanceMixin` and `run_conformance_case()`.
The mixin supplies the shared runtime-Protocol presence check; dimension
mixins add the behavioral obligations their Protocol documents.

## Adding a dimension fixture

1. Read the dimension module and identify observable postconditions and
   invariants. Do not invent a data schema the Protocol does not specify.
2. Create `test_<dimension>.py`.
3. Define `<Dimension>Conformance(ProviderConformanceMixin)` and set
   `provider_protocol`.
4. Add abstract hooks only where an implementation-specific representation
   must be normalized for comparison.
5. Add a concrete compliant case using
   `(<Dimension>Conformance, unittest.TestCase)`.
6. Add a known-bad adapter and a meta-test using `run_conformance_case()` that
   proves the intended test rejects it.
7. If an explicit red run is useful, put the failing concrete case in
   `noncompliant_<dimension>.py`. That name intentionally stays outside
   unittest's default `test*.py` discovery pattern.

The training-bridge fixture checks all four methods through a valid lifecycle:
identifier shape, `append_event()` return shape, idempotent completion, async
export shape, and preservation of event order in a selected trajectory.

## Running the conformance kit

Run these commands from the repository root:

```bash
python -m unittest discover -s src/harness_sdk/conformance -t src

# A single dimension
python -m unittest harness_sdk.conformance.test_training_bridge -v

# The deliberately non-compliant adapter: this command must fail
python -m unittest harness_sdk.conformance.noncompliant_training_bridge -v
```

`pytest` is not installed and will not be installed. Write stdlib `unittest`
fixtures only; do not add pytest tests, fixtures, or `conftest.py`.

## Binding probes

`binding/` holds the binding-level probes (`hcp conform`, see the top-level
`README.md`): they run a harness with its shipped adapter against a scripted
model and a decision service, and read the disk to see whether a call ran.
`test_binding_conformance.py` runs them against the bundled fake harness
(`binding/fake_harness.py`) and against its deliberately broken variants, each
of which must fail exactly the probes aimed at its flaw. It also checks the
judging rules on hand-built evidence: a control that did nothing cannot excuse
a call that ran under the adapter, a hung or failing control fails, a hung
harness fails `forced_hook_timeout` and `service_down`, and a write tool whose
required arguments cannot be filled is reported, not used. The real harnesses
run only with `HCP_CONFORM_E2E=1`, `HCP_CONFORM_ROOT` and, optionally,
`HCP_CONFORM_INSTALL_ROOT`; that test asserts the exact `not-applicable` set
per harness (only OpenClaw's `result_rewrite`) and that each harness's
file-write path was exercised.

## Runtime Protocol limitation

The structural check proves only that the named attributes exist. The worked
behavioral calls additionally catch incompatible call shapes that fail for the
specific arguments exercised and catch non-idempotent completion. They do not
verify annotations, parameter names not exercised, every default, covariance,
or complete semantic fidelity of arbitrary export formats. Deeper
per-dimension work must add those checks when its data models make them
observable.
