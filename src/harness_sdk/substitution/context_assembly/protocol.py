"""Protocol surface for the context-assembly capability.

See the package docstring (``harness_sdk.substitution.context_assembly``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.context_assembly.models import (
    AssemblyRequest,
    AssemblyResult,
    DynamicContextRequest,
    DynamicContextResult,
    InstructionContextRequest,
    InstructionContextResult,
    MessageBuildRequest,
    MessageBuildResult,
    RenderedPrompt,
    SystemPromptRequest,
    TurnContextRequest,
    TurnContextResult,
)


@runtime_checkable
class ContextAssemblyProvider(Protocol):
    """Core context-assembly contract: render, project, and bound one model input.

    The three builders plus ``assemble`` *are* the dimension. ``assemble`` alone is not a
    core, because its ``AssemblyRequest`` carries an already-rendered prompt and an
    already-built message projection — the builders produce its inputs, so a caller cannot
    reach ``assemble`` without them.

    Instruction discovery and turn contribution are genuinely optional and are declared as
    their own extensions below: a harness with no workspace concept needs neither, and a
    contract that required them would be one such a harness could not satisfy.
    """

    def build_system_prompt(
        self,
        request: SystemPromptRequest,
    ) -> RenderedPrompt:
        """Render ordered stable prompt parts and discovered instructions.

        The result names contributing source IDs in rendered order and leaves
        every input record unchanged.

        The provider owns rendering and source-order accounting for the
        complete prompt surface.
        """
        ...

    def build_dynamic_context(
        self,
        request: DynamicContextRequest,
    ) -> DynamicContextResult:
        """Render selected turn contributions as normalized message entries.

        Data-authority content remains visibly delimited from instructions;
        placement, priority, retention, cache stability, and source identity
        survive rendering.

        Every rendered contribution retains explicit source identity so later
        budgeting and diagnostics do not infer provenance from text.
        """
        ...

    async def build_input_messages(
        self,
        request: MessageBuildRequest,
    ) -> MessageBuildResult:
        """Return a fresh ordered projection ending in the current input.

        History order and complete tool-call/result groups are preserved.
        Storage, continuation decisions, attachment resolution, persistence,
        and compaction happen before this operation.

        The projection is request-local and cannot become canonical stored
        history.
        """
        ...

    async def assemble(
        self,
        request: AssemblyRequest,
    ) -> AssemblyResult:
        """Return the complete bounded model-input context or a typed failure.

        The estimate covers system prompt, returned messages, and unchanged
        full tool definitions. Every permitted reduction is reported by source
        ID; required material and tool-call/result structure remain intact.

        Budgeting is atomic across prompt, messages, and tools. Callers must
        not budget or reassemble those surfaces independently after the
        provider returns.
        """
        ...


@runtime_checkable
class ContextInstructionsProvider(ContextAssemblyProvider, Protocol):
    """Extension ``instructions``: discover workspace and project instruction documents.

    Separable because instruction discovery presumes a filesystem scope the dimension does
    not otherwise require. ``build_system_prompt`` accepts already-resolved
    ``InstructionDocument`` records, so a harness whose instructions arrive from a registry,
    a request field, or nowhere at all renders a complete system prompt without ever
    implementing discovery.
    """

    async def load_instruction_context(
        self,
        request: InstructionContextRequest,
    ) -> InstructionContextResult:
        """Resolve and bound ordered workspace and project instructions.

        Every considered source reports an included, truncated, or omitted
        disposition. Discovery performs no final request-token budgeting.

        Discovery returns resolved documents only; it does not render the
        final prompt or inspect mutable model history.
        """
        ...


@runtime_checkable
class ContextContributionsProvider(ContextAssemblyProvider, Protocol):
    """Extension ``contributions``: open per-turn context to authorized third parties.

    Independent of ``instructions`` — a harness may accept turn contributions with no
    filesystem instructions, or discover instructions and keep its turn sections closed.
    ``build_dynamic_context`` renders whatever contributions it is handed, so a harness whose
    turn sections are a fixed internal registry provides the core without opening this seam.
    """

    async def contribute_turn_context(
        self,
        request: TurnContextRequest,
    ) -> TurnContextResult:
        """Return composable, authorized model context for one turn.

        The provider may consume host-supplied memory output among the
        candidates but does not retrieve, persist, or compact memory.

        Each contribution remains an explicit authorized record until
        rendering, preserving placement and provenance.
        """
        ...
