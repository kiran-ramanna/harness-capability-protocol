# Contributing

## Development setup

The library has no third-party runtime dependencies. Development tools are in
the PEP 735 `dev` dependency group. Install the project and that group with
`uv`:

```sh
uv sync --group dev
source .venv/bin/activate
```

Run the lint and type checks before submitting a change:

```sh
ruff check .
mypy src/harness_sdk
```

## Tests

This project uses stdlib `unittest`. Shared infrastructure has ordinary unit tests
(129 in `tests/`), and the capability conformance suite contains 955 tests.
**Do not add `pytest`, fixtures, or `conftest.py`.**

```sh
python -m unittest discover -s tests -t .
python -m unittest discover -s src/harness_sdk/conformance -t src
```

Every capability-bearing dimension ships a compliant adapter and a deliberately
non-compliant one. The non-compliant adapter must be run and observed
**failing** before its fixture is trusted:

```sh
python -m unittest harness_sdk.conformance.noncompliant_training_bridge -v
```

### A red case must fail, not break

`FAILED (failures=1)` means the fixture rejected the bad adapter. `FAILED (errors=1)`
means the red case itself is broken — a renamed adapter, a bad import — and proves nothing.
`NO TESTS RAN` (exit 5) proves less still. All three exit non-zero, so *"it exited non-zero"*
is not evidence that anything was checked.

`conformance/test_red_case_modules.py` asserts the difference for every
`noncompliant_*` module, and CI's red-case step now demands a `failures=` line with no
`errors=`. Both were added because the previous check accepted all three outcomes equally.

There are two legitimate red-module shapes, and the registry check knows about both:

| Shape | Example | How it is proven |
|---|---|---|
| **Runnable** — declares its own `TestCase` driving the real fixture | `noncompliant_training_bridge` | running it yields ≥1 failure and 0 errors |
| **Library** — exports bad adapters, asserts nothing itself | `noncompliant_resolution` | the matching `test_*.py` imports it, and every exported adapter is named by a discoverable test |

Either is fine. What is not fine is a third state: a module nothing runs and nothing
imports, which reads as coverage and is not.

## Adding a dimension fixture

1. Read the dimension module and identify observable postconditions and
   invariants. Do not invent a data schema the `Protocol` does not specify.
2. Define `<Dimension>Conformance(ProviderConformanceMixin)` and set
   `provider_protocol`.
3. Add a concrete compliant case using
   `(<Dimension>Conformance, unittest.TestCase)`.
4. Add a known-bad adapter plus a meta-test using `run_conformance_case()`
   proving the intended test rejects it. `test_red_case_modules.py` enforces
   this step: a red module that nothing runs and nothing imports fails the
   suite, so the fixture cannot ship half-wired.

Behavioural checks are required. `isinstance(provider, SomeProtocol)` alone is
insufficient: a `runtime_checkable` `Protocol` checks attribute presence, not
signatures or behaviour.

## Changing a contract

Implementation is the sharpest test a contract gets, so contracts are expected to change while harnesses
are being adapted to them. What must not happen is a contract quietly reshaping itself around whichever
harness is being implemented at the time — that produces one harness's design wearing a neutral name, and
the next harness will not fit.

Classify the change before making it.

| Class | Definition | Action |
|---|---|---|
| **A — Defect** | The contract is internally inconsistent, self-contradictory, or unimplementable by *any* harness. | Fix it. No further argument needed. |
| **B — Generalisation** | Implementation reveals a real case the contract cannot express, and the case is not specific to the harness that found it. | Fix it, and record the second-harness argument below. |
| **C — Accommodation** | The contract *can* express the behaviour; the harness in hand simply does it differently. | **Do not change the contract.** Translate in the adapter. |

**The test separating B from C is mechanical, not a matter of judgement:**

> Name a *second, independent* harness, and the specific construct in it that needs this change.
> If you cannot name one, the change is Class C.

These contracts were derived by comparing more than one harness precisely so this question is answerable
with evidence. **Class C is the expected answer most of the time.** A run of Class B changes outnumbering
Class C is a signal that the neutrality is eroding — stop and review the recent ones.

### Class D — a binding beside the contract

The table above classifies *changes to a contract*. A fourth kind of proposal changes no contract line at
all: it adds a module **beside** one, offering an optional way to reach the contract's behaviour — a
transport binding, a serialisation, an address record. `substitution/memory_management/http_binding.py`
and its `remote.py` client are the worked example; `federation/tool_ecosystem` already carried the shape
before either existed, in `RemoteToolEndpoint`.

Run A/B/C on one of these and it misfires in a way worth naming, because it has already happened here.
Zero contract lines change, so "did the contract need to change?" is trivially *no*; the mechanical
question then returns Class C, whose prescribed action is *translate in the harness and record a delta* —
the exact opposite of what the proposal does. A reviewer following the rule faithfully approves a
thousand-line addition to this repo on the strength of an argument that, read closely, says it should
have gone in the other one.

**The question a binding has to answer is not B-vs-C. It is: does this repo host it at all?** That is a
scope decision, and it is the repo owner's. Two harnesses agreeing on a contract but each inventing its
own JSON for it have not finished agreeing — which is the case *for* hosting. Against it: every binding
is surface this repo must keep working, and a binding nobody has a second implementation of is one
harness's client wearing a neutral name, which is the failure mode the whole classification exists to
prevent.

If the answer is yes, the binding carries these:

1. **The contract must not import it.** A harness serving the dimension in-process has to be able to
   import the contract without pulling in a codec. Enforce it statically — an import edge is a static
   property, and a runtime check cannot see one, because by the time it runs everything is imported.
   `conformance/test_memory_http_binding.py::TheContractDoesNotDependOnTheBinding` is the pattern.
2. **Shared shapes go in `common/`, not in the dimension.** The second dimension to go remote must find
   one vocabulary, not one per dimension. `common/remote.py` holds the endpoint and auth records for
   this reason, and it was extracted only after a dimension had duplicated a thinner version of one.
3. **Version the payload, and check the version on decode.** A declared-but-unused version constant is
   worse than none: it reads as compatibility handling to everyone downstream while providing none.
4. **State the auth story explicitly, even when the answer is "none yet".** A binding that carries
   tenant-scoped state and no credential is a real limitation, and the place a reader looks for it is
   the endpoint record.
5. Gates, exact CI count, `CHANGELOG.md` and a version bump, exactly as for Class A and B.

### Obligations for a Class A or B change

1. The existing gates stay green: `ruff`, `mypy`, the leak-pattern check, and the conformance suite.
2. **The conformance count in CI is asserted exactly, not merely as "green".** Changing a contract means
   changing that number by hand. That is a deliberate speed bump; do not route around it by relaxing the
   assertion.
3. If the change adds or moves an operation, update `harness_sdk/common/operations.py`. The registry is the
   authority for what operations exist, and `conformance/test_operations.py` verifies it against the real
   `Protocol` classes — including the core/extension division, wherever a dimension declares one.
4. Preserve required-ness. If a field or invariant was mandatory, it stays mandatory unless relaxing it is
   itself the change being argued. Silently widening a contract is the most common way one of these
   changes goes wrong.
5. Add a `CHANGELOG.md` entry and bump the version. Consumers pin exact versions; an unversioned change is
   invisible to them.

Before 1.0 the README permits capability constants to change without a deprecation period. That governs
*how much notice* a change needs — not *whether it is justified*. The classification above is what
decides the latter, and it applies at every version.
