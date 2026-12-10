"""Typed dataclasses and schema parser for deterministic JSON workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Union

WORKFLOW_FORMAT_VERSION = "1.0"


class WorkflowParseError(ValueError):
    """Raised when a raw workflow JSON dictionary has invalid structural fields."""


class StepKind(str, Enum):
    """Supported workflow step types."""

    CALL_OPERATION = "call_operation"
    COLLECT_INPUT = "collect_input"
    CONFIRM_ACTION = "confirm_action"
    CHECK_JOB_STATUS = "check_job_status"
    FINISH = "finish"


class RunStatus(str, Enum):
    """Lifecycle states of a workflow execution run."""

    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    WAITING_CONFIRMATION = "waiting_confirmation"
    QUEUED = "queued"
    REAUTH_REQUIRED = "reauth_required"
    UNKNOWN_OUTCOME = "unknown_outcome"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TransitionAction(str, Enum):
    """Imperative action requested by the pure workflow reducer."""

    CALL_OPERATION = "call_operation"
    WAIT_INPUT = "wait_input"
    WAIT_CONFIRMATION = "wait_confirmation"
    WAIT_QUEUED = "wait_queued"
    CHECK_JOB_STATUS = "check_job_status"
    FINISH = "finish"
    FAIL = "fail"


@dataclass(frozen=True)
class CallOperationStep:
    """Invoke a granted OpenAPI operation and project response fields into state."""

    step_id: str
    operation_key: str
    next_step: str
    input_bindings: dict[str, Any] = field(default_factory=dict)
    output_mappings: dict[str, str] = field(default_factory=dict)
    on_error: Optional[str] = None
    kind: str = StepKind.CALL_OPERATION.value


@dataclass(frozen=True)
class CollectInputStep:
    """Pause and collect validated user input or option selections into state."""

    step_id: str
    prompt: str
    fields: list[dict[str, Any]]
    next_step: str
    kind: str = StepKind.COLLECT_INPUT.value


@dataclass(frozen=True)
class ConfirmActionStep:
    """Pause for explicit user confirmation before a sensitive action."""

    step_id: str
    prompt: str
    on_confirmed: str
    operation_key: Optional[str] = None
    summary_bindings: dict[str, Any] = field(default_factory=dict)
    on_cancelled: Optional[str] = None
    kind: str = StepKind.CONFIRM_ACTION.value


@dataclass(frozen=True)
class CheckJobStatusStep:
    """Poll an upstream job status operation and branch on pending/ready/failed enums."""

    step_id: str
    operation_key: str
    job_id_binding: str
    input_bindings: dict[str, Any]
    status_pointer: str
    pending_statuses: list[str]
    ready_statuses: list[str]
    failed_statuses: list[str]
    on_ready: str
    result_mappings: dict[str, str] = field(default_factory=dict)
    error_pointer: Optional[str] = None
    on_pending: Optional[str] = None
    on_failed: Optional[str] = None
    kind: str = StepKind.CHECK_JOB_STATUS.value


@dataclass(frozen=True)
class FinishStep:
    """Terminate the workflow run with a projected result payload."""

    step_id: str
    outcome: str = "completed"
    message: str = ""
    result_bindings: dict[str, Any] = field(default_factory=dict)
    kind: str = StepKind.FINISH.value


WorkflowStep = Union[
    CallOperationStep,
    CollectInputStep,
    ConfirmActionStep,
    CheckJobStatusStep,
    FinishStep,
]


@dataclass(frozen=True)
class WorkflowDefinition:
    """Top-level validated workflow graph definition."""

    format_version: str
    workflow_key: str
    start_step: str
    steps: dict[str, WorkflowStep]
    max_auto_transitions: int = 8
    title: str = ""
    description: str = ""


@dataclass(frozen=True)
class ValidationIssue:
    """Structured publish-time workflow validation error."""

    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "message": self.message,
            "path": self.path,
        }


@dataclass(frozen=True)
class ValidationReport:
    """Result of static workflow validation."""

    valid: bool
    errors: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "errors": [err.to_dict() for err in self.errors],
            "valid": self.valid,
        }


@dataclass(frozen=True)
class RunState:
    """Immutable snapshot of a workflow run's persisted state."""

    current_step: str
    status: RunStatus = RunStatus.RUNNING
    state: dict[str, Any] = field(default_factory=dict)
    pending_prompt: Optional[dict[str, Any]] = None
    pending_confirmation: Optional[dict[str, Any]] = None
    job_id: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    error: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_step": self.current_step,
            "error": self.error,
            "job_id": self.job_id,
            "pending_confirmation": self.pending_confirmation,
            "pending_prompt": self.pending_prompt,
            "result": self.result,
            "state": self.state,
            "status": self.status.value,
        }


@dataclass(frozen=True)
class TransitionDecision:
    """Pure output of stepping the workflow state machine."""

    next_state: RunState
    action: TransitionAction
    operation_key: Optional[str] = None
    mapped_arguments: Optional[dict[str, Any]] = None
    events: list[dict[str, Any]] = field(default_factory=list)
    end_turn: bool = False
    auto_transitions_used: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value,
            "auto_transitions_used": self.auto_transitions_used,
            "end_turn": self.end_turn,
            "events": list(self.events),
            "mapped_arguments": self.mapped_arguments,
            "next_state": self.next_state.to_dict(),
            "operation_key": self.operation_key,
        }


def _parse_step(step_id: str, raw_step: Any) -> WorkflowStep:
    """Parse a single raw step dict into its typed WorkflowStep dataclass."""
    if not isinstance(raw_step, dict):
        raise WorkflowParseError(f"Step '{step_id}' must be an object.")

    kind = raw_step.get("kind")
    if kind == StepKind.CALL_OPERATION.value:
        return CallOperationStep(
            step_id=step_id,
            operation_key=str(raw_step.get("operation_key") or ""),
            next_step=str(raw_step.get("next_step") or ""),
            input_bindings=dict(raw_step.get("input_bindings") or {}),
            output_mappings=dict(raw_step.get("output_mappings") or {}),
            on_error=raw_step.get("on_error"),
        )

    if kind == StepKind.COLLECT_INPUT.value:
        raw_fields = raw_step.get("fields")
        if not isinstance(raw_fields, list):
            raise WorkflowParseError(
                f"Step '{step_id}' (collect_input) requires 'fields' to be a list."
            )
        return CollectInputStep(
            step_id=step_id,
            prompt=str(raw_step.get("prompt") or ""),
            fields=[dict(item) for item in raw_fields if isinstance(item, dict)],
            next_step=str(raw_step.get("next_step") or ""),
        )

    if kind == StepKind.CONFIRM_ACTION.value:
        return ConfirmActionStep(
            step_id=step_id,
            prompt=str(raw_step.get("prompt") or ""),
            operation_key=raw_step.get("operation_key"),
            summary_bindings=dict(raw_step.get("summary_bindings") or {}),
            on_confirmed=str(raw_step.get("on_confirmed") or ""),
            on_cancelled=raw_step.get("on_cancelled"),
        )

    if kind == StepKind.CHECK_JOB_STATUS.value:
        return CheckJobStatusStep(
            step_id=step_id,
            operation_key=str(raw_step.get("operation_key") or ""),
            job_id_binding=str(raw_step.get("job_id_binding") or ""),
            input_bindings=dict(raw_step.get("input_bindings") or {}),
            status_pointer=str(raw_step.get("status_pointer") or ""),
            pending_statuses=list(raw_step.get("pending_statuses") or []),
            ready_statuses=list(raw_step.get("ready_statuses") or []),
            failed_statuses=list(raw_step.get("failed_statuses") or []),
            result_mappings=dict(raw_step.get("result_mappings") or {}),
            error_pointer=raw_step.get("error_pointer"),
            on_pending=raw_step.get("on_pending"),
            on_ready=str(raw_step.get("on_ready") or ""),
            on_failed=raw_step.get("on_failed"),
        )

    if kind == StepKind.FINISH.value:
        return FinishStep(
            step_id=step_id,
            outcome=str(raw_step.get("outcome") or "completed"),
            message=str(raw_step.get("message") or ""),
            result_bindings=dict(raw_step.get("result_bindings") or {}),
        )

    raise WorkflowParseError(
        f"Step '{step_id}' has unknown kind '{kind}'. Expected one of {[k.value for k in StepKind]}."
    )


def parse_workflow_definition(raw: dict[str, Any]) -> WorkflowDefinition:
    """Parse a raw workflow dictionary into a typed WorkflowDefinition."""
    if not isinstance(raw, dict):
        raise WorkflowParseError("Workflow definition must be a JSON object.")

    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, dict):
        raise WorkflowParseError(
            "Workflow definition 'steps' must be an object mapping step_id -> step."
        )

    parsed_steps: dict[str, WorkflowStep] = {}
    for step_id, raw_step in raw_steps.items():
        if not isinstance(step_id, str) or not step_id.strip():
            raise WorkflowParseError("Step IDs must be non-empty strings.")
        parsed_steps[step_id] = _parse_step(step_id, raw_step)

    max_auto = raw.get("max_auto_transitions", 8)
    if not isinstance(max_auto, int) or isinstance(max_auto, bool):
        raise WorkflowParseError("'max_auto_transitions' must be an integer.")

    return WorkflowDefinition(
        format_version=str(raw.get("format_version") or ""),
        workflow_key=str(raw.get("workflow_key") or ""),
        start_step=str(raw.get("start_step") or ""),
        max_auto_transitions=max_auto,
        steps=parsed_steps,
        title=str(raw.get("title") or ""),
        description=str(raw.get("description") or ""),
    )
