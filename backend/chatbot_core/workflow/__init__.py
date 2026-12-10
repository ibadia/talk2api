"""Pure workflow validator, pointer resolver, and state-machine reducer (zero Django imports)."""

from __future__ import annotations

from typing import Any

from chatbot_core.workflow.pointer import (
    BindingResolutionError,
    PointerResolutionError,
    decode_pointer_tokens,
    resolve_binding,
    resolve_json_pointer,
    validate_binding_value,
    validate_json_pointer,
)
from chatbot_core.workflow.types import (
    WORKFLOW_FORMAT_VERSION,
    CallOperationStep,
    CheckJobStatusStep,
    CollectInputStep,
    ConfirmActionStep,
    FinishStep,
    RunState,
    RunStatus,
    StepKind,
    TransitionAction,
    TransitionDecision,
    ValidationIssue,
    ValidationReport,
    WorkflowDefinition,
    WorkflowParseError,
    WorkflowStep,
    parse_workflow_definition,
)
from chatbot_core.workflow.validator import (
    extract_referenced_operation_keys,
    validate_workflow_definition,
)

__all__ = [
    "WORKFLOW_FORMAT_VERSION",
    "BindingResolutionError",
    "CallOperationStep",
    "CheckJobStatusStep",
    "CollectInputStep",
    "ConfirmActionStep",
    "FinishStep",
    "PointerResolutionError",
    "RunState",
    "RunStatus",
    "StepKind",
    "TransitionAction",
    "TransitionDecision",
    "ValidationIssue",
    "ValidationReport",
    "WorkflowDefinition",
    "WorkflowParseError",
    "WorkflowStep",
    "decode_pointer_tokens",
    "extract_referenced_operation_keys",
    "parse_workflow_definition",
    "replay_golden_trace",
    "resolve_binding",
    "resolve_json_pointer",
    "step_workflow",
    "validate_binding_value",
    "validate_json_pointer",
    "validate_workflow_definition",
]

_LAZY_REDUCER_EXPORTS = frozenset({"replay_golden_trace", "step_workflow"})


def __getattr__(name: str) -> Any:
    if name in _LAZY_REDUCER_EXPORTS:
        from chatbot_core.workflow import reducer

        return getattr(reducer, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
