"""Reference providers for the dimensions the binding drives.

Each provider implements the existing Protocol classes of its dimension and passes that
dimension's conformance kit. They are small, dependency-free and deterministic, meant as a
working baseline and as executable documentation of the contracts, not as production
backends:

* :class:`PolicyGuard` (``control_safety``): rule-driven content gate, action guard,
  secret redaction, admission and run limits, with enforce and shadow modes;
* :class:`ChainedRecorder` (``observability``): hash-chained in-memory recorder with
  retention and replay (``SPEC.md`` §5);
* :class:`JsonStorage` (``durable_storage``): JSON unit documents on a memory or directory
  medium, which backs the binding's recovery journal (``SPEC.md`` §6);
* :class:`DeclaredChainModelSelection` (``model_selection``): declared candidate chain
  with fallback and outcome-driven availability (``SPEC.md`` §7);
* :class:`ToolGrants` (``tool_ecosystem``): least-privilege tool-call policy from a declared
  JSON grant document (deny unlisted tools, argument constraints, session-state
  preconditions), with enforce and shadow modes; :class:`GrantedToolEcosystem` puts the same
  grants in front of a complete ``tool_ecosystem`` provider (``SPEC.md`` [P-3], §12).
"""

from __future__ import annotations

from harness_sdk.reference.commands import (
    DEFAULT_PROTECTED_ROOTS,
    CommandFinding,
    destructive_command,
    protected_write,
)
from harness_sdk.reference.control_safety import (
    DEFAULT_SECRET_PATTERNS,
    ContentRule,
    PolicyGuard,
    ProviderMode,
    RuleAction,
    SecretPattern,
)
from harness_sdk.reference.durable_storage import (
    DirectoryMedium,
    JsonStorage,
    Medium,
    MemoryMedium,
)
from harness_sdk.reference.model_selection import DeclaredChainModelSelection
from harness_sdk.reference.observability import ChainedRecorder
from harness_sdk.reference.tool_grants import (
    GRANT_FORMAT,
    GrantCode,
    GrantDocumentError,
    GrantedCall,
    GrantedToolEcosystem,
    GrantEffect,
    GrantVerdict,
    Predicate,
    ResultObserver,
    SessionState,
    ToolGrantPolicy,
    ToolGrants,
)

__all__ = [
    "DEFAULT_PROTECTED_ROOTS",
    "DEFAULT_SECRET_PATTERNS",
    "GRANT_FORMAT",
    "ChainedRecorder",
    "CommandFinding",
    "ContentRule",
    "DeclaredChainModelSelection",
    "DirectoryMedium",
    "GrantCode",
    "GrantDocumentError",
    "GrantEffect",
    "GrantVerdict",
    "GrantedCall",
    "GrantedToolEcosystem",
    "JsonStorage",
    "Medium",
    "MemoryMedium",
    "Predicate",
    "ResultObserver",
    "PolicyGuard",
    "ProviderMode",
    "RuleAction",
    "SecretPattern",
    "SessionState",
    "ToolGrantPolicy",
    "ToolGrants",
    "destructive_command",
    "protected_write",
]
