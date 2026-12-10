"""Which operations each dimension has, and which of them are its required core.

``PluginDescriptor.supported_operations`` landed as a free set of strings, so a descriptor
could claim ``"compakt"`` and nothing objected. This registry is the authority that closes
that: it names every operation of every dimension, and marks which form the core an
implementation must provide to be useful at all.

The reasoning for each split is recorded beside the dimension's entry below.

THE CORE IS NOT WHAT THE REFERENCE HARNESS HAPPENS TO IMPLEMENT
--------------------------------------------------------------
It is what a caller cannot do without. Deriving it from one harness's current coverage
would encode that harness's roadmap into the contract — and the reference harness is
itself a partial implementation of at least one dimension, which is the whole reason
extensions exist.

The mechanism follows the shape ``tool_ecosystem`` already had: a core ``Protocol``
keeping the dimension's name, plus one ``Protocol`` per extension. A harness satisfies the
core and whichever extensions it provides.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from harness_sdk.common.dimensions import Dimension, has_slot


@dataclass(frozen=True, slots=True)
class OperationSet:
    """One dimension's operations, divided into the required core and named extensions."""

    core: frozenset[str]
    extensions: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.core:
            raise ValueError("OperationSet.core must name at least one operation")
        seen = set(self.core)
        for name, ops in self.extensions.items():
            if not name or not name.strip():
                raise ValueError("extension names must be non-empty")
            if not ops:
                raise ValueError(f"extension {name!r} must name at least one operation")
            overlap = seen & set(ops)
            if overlap:
                raise ValueError(
                    f"extension {name!r} repeats operations already claimed: "
                    + ", ".join(sorted(overlap))
                )
            seen |= set(ops)

    @property
    def all(self) -> frozenset[str]:
        """Every operation the dimension declares, core and extensions together."""
        out = set(self.core)
        for ops in self.extensions.values():
            out |= set(ops)
        return frozenset(out)


#: Every dimension's operations.
OPERATIONS: dict[Dimension, OperationSet] = {
    Dimension.CONTEXT_ASSEMBLY: OperationSet(
        # `assemble` alone is not a core: its request carries an already-rendered prompt
        # and an already-built projection, so the three builders produce its inputs.
        core=frozenset(
            {
                "build_system_prompt",
                "build_dynamic_context",
                "build_input_messages",
                "assemble",
            }
        ),
        extensions={
            "instructions": frozenset({"load_instruction_context"}),
            "contributions": frozenset({"contribute_turn_context"}),
        },
    ),
    Dimension.MEMORY_MANAGEMENT: OperationSet(
        # Load and save are the dimension. Compaction, recall and retention are three
        # independent capabilities a harness may have in any combination — and the
        # reference harness has the first two and not the third.
        core=frozenset({"load_session", "save_session"}),
        extensions={
            "compaction": frozenset({"assess_compaction", "compact"}),
            "recall": frozenset({"load_user_profile", "search_memory"}),
            "retention": frozenset({"prune_sessions"}),
            "learnings": frozenset({"persist_learning", "recall_learnings"}),
        },
    ),
    Dimension.EXECUTION_ENVIRONMENT: OperationSet(
        # Acquire, execute, release is the minimum to run a command under policy.
        core=frozenset(
            {"acquire_environment", "execute_command", "release_environment"}
        ),
        extensions={
            "workspace_files": frozenset(
                {"resolve_workspace_path", "write_file", "read_file"}
            ),
        },
    ),
    Dimension.CONTROL_SAFETY: OperationSet(
        # Content permission is the irreducible safety function. Admission's pair is
        # inseparable: a grant that is never finalized leaks quota.
        core=frozenset({"evaluate_content"}),
        extensions={
            "actions": frozenset({"authorize_action"}),
            "admission": frozenset({"admit", "finalize_admission"}),
            "run_control": frozenset({"evaluate_run", "cancel_run"}),
            "sanitization": frozenset({"sanitize"}),
        },
    ),
    Dimension.OBSERVABILITY: OperationSet(
        core=frozenset({"publish"}),
        extensions={
            "lifecycle": frozenset({"flush", "close"}),
            "replay": frozenset({"replay"}),
        },
    ),
    Dimension.TRAINING_BRIDGE: OperationSet(
        # The episode lifecycle is indivisible: a half-open episode is not trainable data.
        core=frozenset({"open_episode", "record_event", "seal_episode"}),
        extensions={
            "annotations": frozenset({"write_annotations"}),
            "export": frozenset({"export_training_records"}),
        },
    ),
    Dimension.MODEL_SELECTION: OperationSet(
        # `select_model` returns a decision carrying the candidates it considered, so
        # `catalog` is core rather than an extension.
        core=frozenset(
            {"configured_candidates", "catalog", "resolve_model", "select_model"}
        ),
        extensions={
            "fallback": frozenset({"plan_fallback", "report_outcome"}),
            "reasoning": frozenset({"resolve_reasoning"}),
            # An extension, not core: a harness reaching every model through one
            # ambient key selects models perfectly well without it. Core would make
            # that harness non-conforming for solving the problem at the process edge.
            "credentials": frozenset(
                {"resolve_model_auth", "build_model_auth_headers"}
            ),
        },
    ),
    Dimension.TOOL_ECOSYSTEM: OperationSet(
        # Already split before this registry existed, and the split is the reason the
        # dimension spans two families. Recorded rather than changed.
        core=frozenset(
            {
                "discover_remote_tools",
                "resolve_remote_auth",
                "build_remote_auth_headers",
                "invoke_remote_tool",
                "close_remote_sessions",
            }
        ),
        extensions={
            "substitution": frozenset(
                {
                    "contribute_tool_catalog",
                    "validate_tool_call",
                    "authorize_tool_call",
                    "execute_tool",
                    "project_tool_result",
                }
            ),
        },
    ),
    Dimension.PROTOCOL_ADAPTATION: OperationSet(
        # Accepting a turn without being able to reply is useless, and vice versa.
        core=frozenset({"accept_turn", "render_event"}),
    ),
    Dimension.SUBAGENT_DELEGATION: OperationSet(
        # Both are core, and the pairing is the point. `start_subagent` alone forces a
        # caller to discover support by submitting a task and being refused — a round
        # trip, a payload and a policy decision spent to learn what the backend knew
        # before it was asked. `describe_subagent_capabilities` alone does nothing.
        #
        # No extensions. Continuable children (follow-up, interrupt, list) are a
        # different shape and are deliberately out of scope; adding them as an empty
        # extension name here would advertise a seam that has no contract behind it.
        core=frozenset({"describe_subagent_capabilities", "start_subagent"}),
    ),
    Dimension.DURABLE_STORAGE: OperationSet(
        # All five are core because none of them is optional in practice. A store you
        # can write but not read, or open but not close, is not a partial
        # implementation -- it is an unusable one. There is no smaller useful subset.
        core=frozenset(
            {
                "open_unit",
                "load_all",
                "put_record",
                "delete_record",
                "close_unit",
            }
        ),
        extensions={
            # A backend serving only tabular records is complete and useful, and the
            # descriptor -- not the provider -- decides whether a unit has a global.
            "global_slot": frozenset({"set_global"}),
        },
    ),
    Dimension.EVALUATION_REWARD: OperationSet(
        # `judge` alone is the core. A critic that produces no reward, ingests no human
        # feedback and derives no learning is a complete and useful implementation.
        core=frozenset({"judge"}),
        extensions={
            "reward": frozenset({"derive_reward"}),
            "feedback": frozenset({"record_feedback"}),
            "learning": frozenset({"derive_learning"}),
        },
    ),
}


def operation_set(dimension: Dimension) -> OperationSet:
    """The operations of ``dimension``. Raises for a dimension with no slot."""
    if not has_slot(dimension):
        raise ValueError(
            f"{dimension.value} declares no provider by argument, so it has no operations"
        )
    return OPERATIONS[dimension]


def core_operations(dimension: Dimension) -> frozenset[str]:
    return operation_set(dimension).core


def all_operations(dimension: Dimension) -> frozenset[str]:
    return operation_set(dimension).all


def extension_names(dimension: Dimension) -> tuple[str, ...]:
    """Extension names in declaration order."""
    return tuple(operation_set(dimension).extensions)


def unknown_operations(
    dimension: Dimension, names: frozenset[str]
) -> frozenset[str]:
    """Names that are not operations of ``dimension``.

    This is what turns ``supported_operations`` from a free set of strings into a checked
    claim. A typo is a defect at descriptor construction rather than a mystery at
    resolution.
    """
    return frozenset(names) - all_operations(dimension)


def missing_core(dimension: Dimension, supported: frozenset[str]) -> frozenset[str]:
    """Core operations ``supported`` does not cover. Empty means the core is satisfied."""
    return core_operations(dimension) - frozenset(supported)


def satisfied_extensions(
    dimension: Dimension, supported: frozenset[str]
) -> frozenset[str]:
    """Extensions fully covered by ``supported``.

    Fully, not partially: an extension whose operations are paired — admission's grant and
    finalization, observability's flush and close — is not usable half-implemented, so a
    partial claim counts as absent rather than present.
    """
    have = frozenset(supported)
    return frozenset(
        name
        for name, ops in operation_set(dimension).extensions.items()
        if frozenset(ops) <= have
    )


__all__ = [
    "OPERATIONS",
    "OperationSet",
    "all_operations",
    "core_operations",
    "extension_names",
    "missing_core",
    "operation_set",
    "satisfied_extensions",
    "unknown_operations",
]
