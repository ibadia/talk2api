"""Stateful workflow runner with atomic CAS claims, grant re-checks, 401 reauth, and status polling."""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Optional

import httpx
from django.conf import settings
from django.db import OperationalError
from django.utils import timezone

from apps.conversations.models import (
    Conversation,
    TurnExecutionStatus,
    WorkflowRevision,
    WorkflowRun,
    WorkflowRunStatus,
)
from apps.integrations.models import (
    AttemptStatus,
    ConfirmationStatus,
    OperationConfirmation,
)
from apps.integrations.services.confirmation_service import (
    ConfirmationError,
    consume_confirmation,
    create_confirmation,
)
from apps.integrations.services.executor_service import (
    ExecutionContext,
    _lookup_active_grant,
    execute_operation,
    sanitize_for_audit,
)
from apps.users.services.workspace_service import user_belongs_to_workspace
from chatbot_core.workflow.reducer import step_workflow
from chatbot_core.workflow.types import (
    CheckJobStatusStep,
    RunState,
    RunStatus,
    TransitionAction,
    WorkflowDefinition,
    parse_workflow_definition,
)

logger = logging.getLogger(__name__)

_SQLITE_LOCK_MAX_RETRIES = 6
_GRANT_REVOCATION_CODES = frozenset(
    {
        "OPERATION_GRANT_REVOKED",
        "OPERATION_NOT_GRANTED",
        "OPERATION_UNSUPPORTED",
        "WORKSPACE_MISMATCH",
    }
)


class WorkflowRunnerError(Exception):
    """Base error raised by the workflow runner service."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "WORKFLOW_ERROR",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


class ConcurrentRunClaimError(WorkflowRunnerError):
    """Raised when an atomic CAS claim fails because another worker owns the WorkflowRun."""

    def __init__(
        self,
        message: str = "Workflow run is currently locked by another request; please retry.",
    ) -> None:
        super().__init__(
            message,
            error_code="CONCURRENT_RUN_CLAIM",
            status_code=409,
        )


class WorkflowNotFoundError(WorkflowRunnerError):
    """Raised when a requested published workflow revision cannot be found."""

    def __init__(self, message: str = "Published workflow not found.") -> None:
        super().__init__(
            message,
            error_code="WORKFLOW_NOT_FOUND",
            status_code=404,
        )


class WorkflowAccessDeniedError(WorkflowRunnerError):
    """Raised when an actor does not have permission to access or mutate a WorkflowRun."""

    def __init__(self, message: str = "Access denied for workflow run.") -> None:
        super().__init__(
            message,
            error_code="WORKFLOW_ACCESS_DENIED",
            status_code=403,
        )


@dataclass(frozen=True)
class WorkflowStepOutcome:
    """Result of advancing a workflow run during a conversation turn."""

    run: WorkflowRun
    events: list[dict[str, Any]]
    assistant_text: str
    execution_status: str
    error_code: str = ""


@dataclass(frozen=True)
class StatusCheckOutcome:
    """Result of polling an asynchronous workflow job via status-check."""

    run: WorkflowRun
    events: list[dict[str, Any]]
    checked: bool
    throttled: bool = False
    retry_after_seconds: Optional[int] = None


def _run_with_sqlite_lock_retry(fn: Callable[[], Any]) -> Any:
    for retry in range(_SQLITE_LOCK_MAX_RETRIES):
        try:
            return fn()
        except OperationalError as exc:
            if "locked" in str(exc).lower() and retry < _SQLITE_LOCK_MAX_RETRIES - 1:
                time.sleep(0.015 * (retry + 1))
                continue
            raise
    return fn()


def _acquire_run_claim(run_id: int, expected_version: int, claim_token: str) -> bool:
    """Atomically claim a WorkflowRun via single-statement CAS UPDATE."""
    now = timezone.now()
    updated = _run_with_sqlite_lock_retry(
        lambda: WorkflowRun.objects.filter(
            id=run_id,
            version=expected_version,
            claim_token__isnull=True,
        ).update(
            claim_token=claim_token,
            claimed_at=now,
            updated_at=now,
        )
    )
    return updated == 1


def _release_run_claim(run_id: int, claim_token: str) -> None:
    """Release an active CAS claim token cleanly."""
    now = timezone.now()
    _run_with_sqlite_lock_retry(
        lambda: WorkflowRun.objects.filter(id=run_id, claim_token=claim_token,).update(
            claim_token=None,
            claimed_at=None,
            updated_at=now,
        )
    )


def _persist_run_transition(
    run: WorkflowRun,
    *,
    claim_token: str,
    current_step: str,
    status: str,
    typed_state: dict[str, Any],
    pending_prompt: Optional[dict[str, Any]],
    pending_confirmation_id: Optional[int],
    upstream_job_id: str,
    result_data: Optional[dict[str, Any]],
    error_data: Optional[dict[str, Any]],
    last_checked_at: Any = ...,
    next_check_after: Any = ...,
    check_attempts: Any = ...,
    secrets_to_strip: list[str] | tuple[str, ...] = (),
) -> int:
    """Persist a single workflow state transition and bump optimistic version."""
    now = timezone.now()
    new_version = run.version + 1
    safe_typed_state = sanitize_for_audit(typed_state, secrets_to_strip)
    safe_pending_prompt = (
        sanitize_for_audit(pending_prompt, secrets_to_strip)
        if pending_prompt is not None
        else None
    )
    safe_result_data = (
        sanitize_for_audit(result_data, secrets_to_strip)
        if result_data is not None
        else None
    )
    safe_error_data = (
        sanitize_for_audit(error_data, secrets_to_strip)
        if error_data is not None
        else None
    )
    update_kwargs: dict[str, Any] = {
        "current_step": current_step,
        "status": status,
        "typed_state": safe_typed_state,
        "pending_prompt": safe_pending_prompt,
        "pending_confirmation_id": pending_confirmation_id,
        "upstream_job_id": upstream_job_id or "",
        "result_data": safe_result_data,
        "error_data": safe_error_data,
        "version": new_version,
        "updated_at": now,
    }
    if last_checked_at is not ...:
        update_kwargs["last_checked_at"] = last_checked_at
    if next_check_after is not ...:
        update_kwargs["next_check_after"] = next_check_after
    if check_attempts is not ...:
        update_kwargs["check_attempts"] = check_attempts

    updated = _run_with_sqlite_lock_retry(
        lambda: WorkflowRun.objects.filter(
            id=run.id,
            claim_token=claim_token,
        ).update(**update_kwargs)
    )
    if updated != 1:
        raise ConcurrentRunClaimError(
            "Lost optimistic claim on workflow run during transition persistence."
        )

    run.current_step = current_step
    run.status = status
    run.typed_state = safe_typed_state
    run.pending_prompt = safe_pending_prompt
    run.pending_confirmation_id = pending_confirmation_id
    run.upstream_job_id = upstream_job_id or ""
    run.result_data = safe_result_data
    run.error_data = safe_error_data
    run.version = new_version
    run.updated_at = now
    if last_checked_at is not ...:
        run.last_checked_at = last_checked_at
    if next_check_after is not ...:
        run.next_check_after = next_check_after
    if check_attempts is not ...:
        run.check_attempts = check_attempts
    return new_version


def _build_run_state(
    run: WorkflowRun, *, override_status: Optional[RunStatus] = None
) -> RunState:
    status_enum = override_status or RunStatus(run.status)
    return RunState(
        current_step=run.current_step,
        status=status_enum,
        state=dict(run.typed_state or {}),
        pending_prompt=run.pending_prompt,
        pending_confirmation=None,
        job_id=run.upstream_job_id or None,
        result=run.result_data,
        error=run.error_data,
    )


def _format_target_summary(
    operation_key: str,
    arguments: Any,
    secrets_to_strip: list[str] | tuple[str, ...] = (),
) -> str:
    sanitized = sanitize_for_audit(arguments or {}, secrets_to_strip)
    rendered = json.dumps(sanitized, sort_keys=True, ensure_ascii=False)
    return f"Execute {operation_key} with parameters {rendered}"


def _verify_run_access(run: WorkflowRun, actor) -> None:
    if getattr(actor, "is_superuser", False):
        return
    if not user_belongs_to_workspace(actor, run.workspace_id):
        raise WorkflowAccessDeniedError(
            "Caller is not a member of the run's workspace."
        )
    if run.owner_id != getattr(actor, "pk", None):
        raise WorkflowAccessDeniedError("Caller does not own this workflow run.")


def _derive_assistant_text(
    run: WorkflowRun,
    events: list[dict[str, Any]],
) -> str:
    """Build a concise, factual assistant message from persisted workflow state and events."""
    if run.status == WorkflowRunStatus.WAITING_INPUT:
        prompt = (run.pending_prompt or {}).get(
            "prompt"
        ) or "Please provide the required input."
        val_errors = (run.pending_prompt or {}).get("validation_errors") or []
        if val_errors:
            return (
                f"{prompt} Validation issues: {'; '.join(str(e) for e in val_errors)}"
            )
        return str(prompt)

    if run.status == WorkflowRunStatus.WAITING_CONFIRMATION:
        prompt = (run.pending_prompt or {}).get(
            "prompt"
        ) or "Please confirm this action."
        summary = (run.pending_prompt or {}).get("target_summary") or ""
        return f"{prompt} {summary}".strip()

    if run.status == WorkflowRunStatus.QUEUED:
        job_id = run.upstream_job_id or "pending"
        return (
            f"Job '{job_id}' has been queued and is processing asynchronously. "
            "Check status via the workflow status-check endpoint for completion."
        )

    if run.status == WorkflowRunStatus.REAUTH_REQUIRED:
        return (
            "Upstream authentication is required to continue this workflow. "
            "Please re-authenticate and retry; your progress has been preserved."
        )

    if run.status == WorkflowRunStatus.UNKNOWN_OUTCOME:
        trace_id = (run.error_data or {}).get("trace_id", "")
        return (
            "The upstream write timed out with an ambiguous outcome and was not automatically "
            f"replayed. Use trace_id '{trace_id}' to verify upstream state before retrying."
        )

    if run.status == WorkflowRunStatus.COMPLETED:
        for ev in reversed(events):
            if ev.get("type") == "workflow.completed" and ev.get("message"):
                return str(ev["message"])
        return "Workflow completed successfully."

    if run.status == WorkflowRunStatus.CANCELLED:
        return "Workflow cancelled."

    if run.status == WorkflowRunStatus.FAILED:
        err_msg = (run.error_data or {}).get("message") or "Workflow failed."
        return str(err_msg)

    return "Workflow state updated."


def _get_poll_backoff_settings() -> tuple[int, int, int]:
    base = max(1, int(getattr(settings, "CHATBOT_WORKFLOW_POLL_BASE_SECONDS", 2)))
    maximum = max(base, int(getattr(settings, "CHATBOT_WORKFLOW_POLL_MAX_SECONDS", 60)))
    window = max(
        maximum,
        int(getattr(settings, "CHATBOT_WORKFLOW_MAX_POLL_WINDOW_SECONDS", 1800)),
    )
    return base, maximum, window


def _cancel_pending_confirmation(confirmation_id: Optional[int]) -> None:
    if not confirmation_id:
        return
    now = timezone.now()
    _run_with_sqlite_lock_retry(
        lambda: OperationConfirmation.objects.filter(
            id=confirmation_id,
            status=ConfirmationStatus.PENDING,
        ).update(status=ConfirmationStatus.CANCELLED, updated_at=now)
    )


def start_or_resume_workflow_run(
    conversation: Conversation,
    *,
    actor,
    workflow_key: Optional[str] = None,
    run: Optional[WorkflowRun] = None,
    user_input: Optional[dict[str, Any]] = None,
    confirmation_decision: Optional[str] = None,
    upstream_bearer_token: Optional[str] = None,
    client_turn_id: str = "",
    http_client: Optional[httpx.Client] = None,
    resolver=None,
) -> WorkflowStepOutcome:
    """Start a new WorkflowRun or resume an existing one with atomic CAS claim protection.

    Never holds a database transaction open across outbound HTTP calls.
    """
    secrets_to_strip = [upstream_bearer_token] if upstream_bearer_token else []

    if run is None:
        if not workflow_key:
            raise WorkflowNotFoundError("workflow_key is required to start a workflow.")
        revision = (
            WorkflowRevision.objects.filter(
                workspace_id=conversation.workspace_id,
                assistant_id=conversation.assistant_id,
                workflow_key=workflow_key,
                is_published=True,
            )
            .order_by("-version_number", "-id")
            .first()
        )
        if revision is None:
            raise WorkflowNotFoundError(
                f"No published workflow revision found for workflow_key '{workflow_key}'."
            )
        definition = parse_workflow_definition(revision.definition)
        run = _run_with_sqlite_lock_retry(
            lambda: WorkflowRun.objects.create(
                workspace_id=conversation.workspace_id,
                owner=actor,
                conversation=conversation,
                workflow_revision=revision,
                current_step=definition.start_step,
                status=WorkflowRunStatus.RUNNING,
                typed_state={},
                version=1,
            )
        )
    else:
        _verify_run_access(run, actor)
        if run.conversation_id != conversation.id:
            raise WorkflowAccessDeniedError(
                "Workflow run does not belong to the specified conversation."
            )
        definition = parse_workflow_definition(run.workflow_revision.definition)

    if run.is_terminal:
        return WorkflowStepOutcome(
            run=run,
            events=[],
            assistant_text=_derive_assistant_text(run, []),
            execution_status=TurnExecutionStatus.COMPLETED,
        )

    if run.status == WorkflowRunStatus.UNKNOWN_OUTCOME:
        recovery_event = {
            "type": "workflow.unknown_outcome",
            "run_id": run.id,
            "step_id": run.current_step,
            **(run.error_data or {}),
        }
        return WorkflowStepOutcome(
            run=run,
            events=[recovery_event],
            assistant_text=_derive_assistant_text(run, [recovery_event]),
            execution_status=TurnExecutionStatus.FAILED,
            error_code=(run.error_data or {}).get("code", "UNKNOWN_OUTCOME"),
        )

    claim_token = uuid.uuid4().hex
    expected_version = run.version
    if not _acquire_run_claim(run.id, expected_version, claim_token):
        raise ConcurrentRunClaimError()

    emitted_events: list[dict[str, Any]] = []
    execution_status = TurnExecutionStatus.COMPLETED
    error_code = ""

    try:
        # Re-read authoritative state after winning CAS claim.
        run = WorkflowRun.objects.select_related(
            "workflow_revision",
            "pending_confirmation",
        ).get(pk=run.id)

        was_reauth_resume = run.status == WorkflowRunStatus.REAUTH_REQUIRED
        active_confirmation_id = run.pending_confirmation_id
        pending_prompt_snapshot = run.pending_prompt
        run_state = _build_run_state(
            run,
            override_status=RunStatus.RUNNING if was_reauth_resume else None,
        )

        # Handle cancellation of pending confirmation if user cancelled.
        if (
            run.status == WorkflowRunStatus.WAITING_CONFIRMATION
            and confirmation_decision is not None
            and confirmation_decision.strip().lower() == "cancel"
        ):
            _cancel_pending_confirmation(active_confirmation_id)
            active_confirmation_id = None

        curr_user_input = user_input
        curr_confirmation = confirmation_decision
        curr_op_result: Optional[dict[str, Any]] = None
        auto_used = 0
        max_loop_iterations = max(definition.max_auto_transitions * 2 + 4, 16)

        for _ in range(max_loop_iterations):
            decision = step_workflow(
                definition,
                run_state,
                user_input=curr_user_input,
                operation_result=curr_op_result,
                confirmation_decision=curr_confirmation,
                auto_transitions_used=auto_used,
            )
            curr_user_input = None
            curr_confirmation = None
            curr_op_result = None
            auto_used = decision.auto_transitions_used

            if decision.action == TransitionAction.CALL_OPERATION:
                emitted_events.extend(decision.events)
                step_id = decision.next_state.current_step
                op_key = decision.operation_key or ""
                mapped_args = decision.mapped_arguments or {}

                # Persist RUNNING transition before outbound HTTP call (no open transaction).
                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=step_id,
                    status=WorkflowRunStatus.RUNNING,
                    typed_state=decision.next_state.state,
                    pending_prompt=None,
                    pending_confirmation_id=active_confirmation_id,
                    upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                    result_data=None,
                    error_data=None,
                )

                # If resuming a confirmed mutation after 401 REAUTH_REQUIRED, re-bind
                # a fresh single-use confirmation if the prior one was consumed on the 401 attempt.
                exec_conf_id = active_confirmation_id
                if was_reauth_resume:
                    was_reauth_resume = False
                    grant_for_reauth = _lookup_active_grant(
                        assistant_id=conversation.assistant_id,
                        workspace_id=conversation.workspace_id,
                        operation_key_or_id=op_key,
                    )
                    if (
                        grant_for_reauth is not None
                        and grant_for_reauth.is_enabled
                        and grant_for_reauth.effective_require_confirmation
                    ):
                        existing_conf = (
                            OperationConfirmation.objects.filter(
                                id=exec_conf_id
                            ).first()
                            if exec_conf_id
                            else None
                        )
                        if (
                            existing_conf is None
                            or existing_conf.status != ConfirmationStatus.PENDING
                        ):
                            refreshed_conf = create_confirmation(
                                workspace=conversation.workspace,
                                actor=actor,
                                integration=grant_for_reauth.imported_operation.revision.integration,
                                operation_key=grant_for_reauth.imported_operation.operation_key,
                                arguments=mapped_args,
                                target_summary=_format_target_summary(
                                    grant_for_reauth.imported_operation.operation_key,
                                    mapped_args,
                                    secrets_to_strip,
                                ),
                            )
                            exec_conf_id = refreshed_conf.id
                            active_confirmation_id = refreshed_conf.id

                dedup_key = f"wf:{run.id}:v{run.version}:{step_id}"
                exec_result = execute_operation(
                    ExecutionContext(
                        workspace_id=conversation.workspace_id,
                        actor=actor,
                        assistant=conversation.assistant,
                        caller_context="workflow_runner",
                        upstream_bearer_token=upstream_bearer_token,
                        deduplication_key=dedup_key,
                        confirmation_id=exec_conf_id,
                    ),
                    operation_key_or_id=op_key,
                    arguments=mapped_args,
                    http_client=http_client,
                    resolver=resolver,
                )

                if exec_result.ok:
                    # Ensure any pending confirmation attached to this step is marked consumed.
                    if active_confirmation_id is not None:
                        conf_obj = OperationConfirmation.objects.filter(
                            id=active_confirmation_id,
                            status=ConfirmationStatus.PENDING,
                        ).first()
                        if conf_obj is not None:
                            try:
                                consume_confirmation(
                                    confirmation_id=conf_obj.id,
                                    workspace_id=conversation.workspace_id,
                                    actor_id=getattr(actor, "pk", 0),
                                    operation_key=conf_obj.operation_key,
                                    arguments=mapped_args,
                                )
                            except ConfirmationError:
                                pass
                        active_confirmation_id = None
                    run_state = decision.next_state
                    curr_op_result = {"ok": True, "body": exec_result.data}
                    continue

                # Handle REAUTH_REQUIRED (HTTP 401/403 or missing token) preserving full workflow state.
                if exec_result.status == AttemptStatus.REAUTH_REQUIRED:
                    err_payload = {
                        "attempt_id": exec_result.attempt_id,
                        "code": "UPSTREAM_AUTH_REQUIRED",
                        "http_status": exec_result.http_status,
                        "message": exec_result.message,
                        "operation_key": op_key,
                        "trace_id": exec_result.trace_id,
                    }
                    _persist_run_transition(
                        run,
                        claim_token=claim_token,
                        current_step=step_id,
                        status=WorkflowRunStatus.REAUTH_REQUIRED,
                        typed_state=decision.next_state.state,
                        pending_prompt=pending_prompt_snapshot,
                        pending_confirmation_id=active_confirmation_id,
                        upstream_job_id=decision.next_state.job_id
                        or run.upstream_job_id,
                        result_data=None,
                        error_data=err_payload,
                    )
                    emitted_events.append(
                        {
                            "type": "error",
                            "code": "UPSTREAM_AUTH_REQUIRED",
                            "message": exec_result.message,
                            "run_id": run.id,
                            "step_id": step_id,
                            "trace_id": exec_result.trace_id,
                        }
                    )
                    execution_status = TurnExecutionStatus.REAUTH_REQUIRED
                    error_code = "UPSTREAM_AUTH_REQUIRED"
                    break

                # Handle UNKNOWN_OUTCOME (ambiguous mutation timeout / transport failure).
                if exec_result.status == AttemptStatus.UNKNOWN_OUTCOME:
                    extra = (
                        exec_result.data if isinstance(exec_result.data, dict) else {}
                    )
                    err_payload = {
                        "attempt_id": exec_result.attempt_id,
                        "code": exec_result.error_code,
                        "message": exec_result.message,
                        "operation_key": op_key,
                        "recoverable": True,
                        "trace_id": exec_result.trace_id,
                        **extra,
                    }
                    _persist_run_transition(
                        run,
                        claim_token=claim_token,
                        current_step=step_id,
                        status=WorkflowRunStatus.UNKNOWN_OUTCOME,
                        typed_state=decision.next_state.state,
                        pending_prompt=None,
                        pending_confirmation_id=None,
                        upstream_job_id=decision.next_state.job_id
                        or run.upstream_job_id,
                        result_data=None,
                        error_data=err_payload,
                    )
                    emitted_events.append(
                        {
                            "type": "workflow.unknown_outcome",
                            "run_id": run.id,
                            "step_id": step_id,
                            **err_payload,
                        }
                    )
                    execution_status = TurnExecutionStatus.FAILED
                    error_code = exec_result.error_code
                    break

                # Handle mid-run grant revocation immediately.
                if exec_result.error_code in _GRANT_REVOCATION_CODES:
                    err_payload = {
                        "attempt_id": exec_result.attempt_id,
                        "code": exec_result.error_code,
                        "message": exec_result.message,
                        "operation_key": op_key,
                        "trace_id": exec_result.trace_id,
                    }
                    _persist_run_transition(
                        run,
                        claim_token=claim_token,
                        current_step=step_id,
                        status=WorkflowRunStatus.FAILED,
                        typed_state=decision.next_state.state,
                        pending_prompt=None,
                        pending_confirmation_id=None,
                        upstream_job_id=decision.next_state.job_id
                        or run.upstream_job_id,
                        result_data=None,
                        error_data=err_payload,
                    )
                    emitted_events.append(
                        {
                            "type": "error",
                            "code": exec_result.error_code,
                            "message": exec_result.message,
                            "run_id": run.id,
                            "step_id": step_id,
                            "trace_id": exec_result.trace_id,
                        }
                    )
                    emitted_events.append(
                        {
                            "type": "workflow.failed",
                            "code": exec_result.error_code,
                            "message": exec_result.message,
                            "run_id": run.id,
                            "step_id": step_id,
                        }
                    )
                    execution_status = TurnExecutionStatus.FAILED
                    error_code = exec_result.error_code
                    break

                # Other upstream errors feed back into the reducer (honoring on_error if configured).
                run_state = decision.next_state
                curr_op_result = {
                    "ok": False,
                    "error": exec_result.message,
                    "error_code": exec_result.error_code,
                }
                continue

            if decision.action == TransitionAction.WAIT_INPUT:
                emitted_events.extend(decision.events)
                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=decision.next_state.current_step,
                    status=WorkflowRunStatus.WAITING_INPUT,
                    typed_state=decision.next_state.state,
                    pending_prompt=decision.next_state.pending_prompt,
                    pending_confirmation_id=None,
                    upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                    result_data=None,
                    error_data=None,
                )
                break

            if decision.action == TransitionAction.WAIT_CONFIRMATION:
                step_id = decision.next_state.current_step
                op_key = decision.operation_key or ""
                mapped_args = decision.mapped_arguments or {}
                conf_prompt_payload = dict(
                    decision.next_state.pending_confirmation or {}
                )
                confirmation_obj: Optional[OperationConfirmation] = None
                target_summary = _format_target_summary(
                    op_key, mapped_args, secrets_to_strip
                )

                if op_key:
                    grant = _lookup_active_grant(
                        assistant_id=conversation.assistant_id,
                        workspace_id=conversation.workspace_id,
                        operation_key_or_id=op_key,
                    )
                    if grant is None or not grant.is_enabled:
                        err_code_val = (
                            "OPERATION_GRANT_REVOKED"
                            if grant is not None
                            else "OPERATION_NOT_GRANTED"
                        )
                        err_msg = (
                            "Operation grant has been revoked."
                            if grant is not None
                            else "Operation is not granted on the active assistant revision."
                        )
                        _persist_run_transition(
                            run,
                            claim_token=claim_token,
                            current_step=step_id,
                            status=WorkflowRunStatus.FAILED,
                            typed_state=decision.next_state.state,
                            pending_prompt=None,
                            pending_confirmation_id=None,
                            upstream_job_id=decision.next_state.job_id
                            or run.upstream_job_id,
                            result_data=None,
                            error_data={
                                "code": err_code_val,
                                "message": err_msg,
                                "operation_key": op_key,
                            },
                        )
                        emitted_events.append(
                            {
                                "type": "error",
                                "code": err_code_val,
                                "message": err_msg,
                                "run_id": run.id,
                                "step_id": step_id,
                            }
                        )
                        emitted_events.append(
                            {
                                "type": "workflow.failed",
                                "code": err_code_val,
                                "message": err_msg,
                                "run_id": run.id,
                                "step_id": step_id,
                            }
                        )
                        execution_status = TurnExecutionStatus.FAILED
                        error_code = err_code_val
                        break

                    # Reuse an existing valid pending confirmation on validation retry if present.
                    if (
                        active_confirmation_id is not None
                        and OperationConfirmation.objects.filter(
                            id=active_confirmation_id,
                            status=ConfirmationStatus.PENDING,
                            expires_at__gt=timezone.now(),
                        ).exists()
                    ):
                        confirmation_obj = OperationConfirmation.objects.get(
                            id=active_confirmation_id
                        )
                        target_summary = confirmation_obj.target_summary
                    else:
                        confirmation_obj = create_confirmation(
                            workspace=conversation.workspace,
                            actor=actor,
                            integration=grant.imported_operation.revision.integration,
                            operation_key=grant.imported_operation.operation_key,
                            arguments=mapped_args,
                            target_summary=target_summary,
                        )
                        active_confirmation_id = confirmation_obj.id

                conf_prompt_payload["target_summary"] = target_summary
                if confirmation_obj is not None:
                    conf_prompt_payload["confirmation_id"] = confirmation_obj.id
                    conf_prompt_payload[
                        "expires_at"
                    ] = confirmation_obj.expires_at.isoformat()

                for ev in decision.events:
                    enriched = dict(ev)
                    if enriched.get("type") == "workflow.confirmation_required":
                        enriched["target_summary"] = target_summary
                        if confirmation_obj is not None:
                            enriched["confirmation_id"] = confirmation_obj.id
                            enriched[
                                "expires_at"
                            ] = confirmation_obj.expires_at.isoformat()
                    emitted_events.append(enriched)

                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=step_id,
                    status=WorkflowRunStatus.WAITING_CONFIRMATION,
                    typed_state=decision.next_state.state,
                    pending_prompt=conf_prompt_payload,
                    pending_confirmation_id=(
                        confirmation_obj.id if confirmation_obj is not None else None
                    ),
                    upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                    result_data=None,
                    error_data=None,
                )
                break

            if decision.action in (
                TransitionAction.CHECK_JOB_STATUS,
                TransitionAction.WAIT_QUEUED,
            ):
                base_sec, max_sec, _window = _get_poll_backoff_settings()
                now = timezone.now()
                next_check = now + timedelta(seconds=min(base_sec, max_sec))
                job_id = str(decision.next_state.job_id or run.upstream_job_id or "")

                # Keep step completion events, replace status_check_requested with workflow.queued
                # and end the turn immediately without polling synchronously.
                for ev in decision.events:
                    if ev.get("type") != "workflow.status_check_requested":
                        emitted_events.append(ev)

                if not any(
                    ev.get("type") == "workflow.queued" for ev in emitted_events
                ):
                    emitted_events.append(
                        {
                            "type": "workflow.queued",
                            "run_id": run.id,
                            "step_id": decision.next_state.current_step,
                            "job_id": job_id,
                            "job_status": "queued",
                            "next_check_after": next_check.isoformat(),
                        }
                    )

                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=decision.next_state.current_step,
                    status=WorkflowRunStatus.QUEUED,
                    typed_state=decision.next_state.state,
                    pending_prompt=None,
                    pending_confirmation_id=None,
                    upstream_job_id=job_id,
                    result_data=None,
                    error_data=None,
                    next_check_after=next_check,
                    check_attempts=0,
                )
                break

            if decision.action in (TransitionAction.FINISH, TransitionAction.FAIL):
                emitted_events.extend(decision.events)
                final_status = decision.next_state.status.value
                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=decision.next_state.current_step,
                    status=final_status,
                    typed_state=decision.next_state.state,
                    pending_prompt=None,
                    pending_confirmation_id=None,
                    upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                    result_data=decision.next_state.result,
                    error_data=decision.next_state.error,
                    next_check_after=None,
                )
                if final_status == WorkflowRunStatus.FAILED:
                    execution_status = TurnExecutionStatus.FAILED
                    error_code = str(
                        (decision.next_state.error or {}).get("code")
                        or "WORKFLOW_FAILED"
                    )
                break
    finally:
        _release_run_claim(run.id, claim_token)

    run = WorkflowRun.objects.select_related(
        "workflow_revision",
        "pending_confirmation",
    ).get(pk=run.id)
    sanitized_events = sanitize_for_audit(emitted_events, secrets_to_strip)
    assistant_text = sanitize_for_audit(
        _derive_assistant_text(run, sanitized_events),
        secrets_to_strip,
    )
    return WorkflowStepOutcome(
        run=run,
        events=sanitized_events,
        assistant_text=assistant_text,
        execution_status=execution_status,
        error_code=error_code,
    )


def check_workflow_run_status(
    run: WorkflowRun,
    *,
    actor,
    upstream_bearer_token: Optional[str] = None,
    force: bool = False,
    http_client: Optional[httpx.Client] = None,
    resolver=None,
) -> StatusCheckOutcome:
    """Poll the upstream job status for a QUEUED WorkflowRun with backoff and CAS locking."""
    _verify_run_access(run, actor)
    secrets_to_strip = [upstream_bearer_token] if upstream_bearer_token else []

    run = WorkflowRun.objects.select_related(
        "workflow_revision",
        "conversation",
        "conversation__assistant",
        "pending_confirmation",
    ).get(pk=run.id)

    if run.is_terminal:
        return StatusCheckOutcome(
            run=run,
            events=[],
            checked=False,
            throttled=False,
        )

    definition: WorkflowDefinition = parse_workflow_definition(
        run.workflow_revision.definition
    )
    step = definition.steps.get(run.current_step)
    if not isinstance(step, CheckJobStatusStep):
        raise WorkflowRunnerError(
            f"Workflow run is at step '{run.current_step}', which is not a status-check step.",
            error_code="NOT_A_STATUS_CHECK_STEP",
            status_code=400,
        )

    base_sec, max_sec, max_window_sec = _get_poll_backoff_settings()
    now = timezone.now()

    # Enforce maximum polling window before contacting upstream.
    elapsed_seconds = (now - run.created_at).total_seconds()
    if elapsed_seconds > max_window_sec:
        claim_token = uuid.uuid4().hex
        if not _acquire_run_claim(run.id, run.version, claim_token):
            raise ConcurrentRunClaimError()
        try:
            err_payload = {
                "code": "POLL_WINDOW_EXCEEDED",
                "message": "Maximum workflow polling window exceeded.",
                "elapsed_seconds": int(elapsed_seconds),
                "max_window_seconds": max_window_sec,
            }
            _persist_run_transition(
                run,
                claim_token=claim_token,
                current_step=run.current_step,
                status=WorkflowRunStatus.FAILED,
                typed_state=dict(run.typed_state or {}),
                pending_prompt=None,
                pending_confirmation_id=None,
                upstream_job_id=run.upstream_job_id,
                result_data=None,
                error_data=err_payload,
                last_checked_at=now,
                next_check_after=None,
            )
            events = [
                {
                    "type": "workflow.failed",
                    "code": "POLL_WINDOW_EXCEEDED",
                    "message": err_payload["message"],
                    "run_id": run.id,
                    "step_id": run.current_step,
                    "job_id": run.upstream_job_id,
                }
            ]
        finally:
            _release_run_claim(run.id, claim_token)
        run.refresh_from_db()
        return StatusCheckOutcome(run=run, events=events, checked=False)

    # Enforce exponential backoff unless caller forces check or next_check_after is due.
    if (
        not force
        and run.status == WorkflowRunStatus.QUEUED
        and run.next_check_after is not None
        and now < run.next_check_after
    ):
        retry_after = max(1, int((run.next_check_after - now).total_seconds()))
        return StatusCheckOutcome(
            run=run,
            events=[],
            checked=False,
            throttled=True,
            retry_after_seconds=retry_after,
        )

    claim_token = uuid.uuid4().hex
    if not _acquire_run_claim(run.id, run.version, claim_token):
        raise ConcurrentRunClaimError()

    emitted_events: list[dict[str, Any]] = []
    try:
        run = WorkflowRun.objects.select_related(
            "workflow_revision",
            "conversation",
            "conversation__assistant",
            "pending_confirmation",
        ).get(pk=run.id)

        run_state = _build_run_state(run, override_status=RunStatus.RUNNING)
        decision = step_workflow(definition, run_state)
        if decision.action != TransitionAction.CHECK_JOB_STATUS:
            emitted_events.extend(decision.events)
            _persist_run_transition(
                run,
                claim_token=claim_token,
                current_step=decision.next_state.current_step,
                status=decision.next_state.status.value,
                typed_state=decision.next_state.state,
                pending_prompt=None,
                pending_confirmation_id=None,
                upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                result_data=decision.next_state.result,
                error_data=decision.next_state.error,
                last_checked_at=now,
                next_check_after=None,
            )
            return StatusCheckOutcome(
                run=WorkflowRun.objects.select_related("workflow_revision").get(
                    pk=run.id
                ),
                events=sanitize_for_audit(emitted_events, secrets_to_strip),
                checked=True,
            )

        op_key = decision.operation_key or step.operation_key
        mapped_args = decision.mapped_arguments or {}
        next_attempt_num = run.check_attempts + 1
        dedup_key = f"wf:{run.id}:poll:{next_attempt_num}:v{run.version}"

        # Outbound HTTP call runs OUTSIDE any DB transaction.
        exec_result = execute_operation(
            ExecutionContext(
                workspace_id=run.workspace_id,
                actor=actor,
                assistant=run.conversation.assistant,
                caller_context="workflow_runner",
                upstream_bearer_token=upstream_bearer_token,
                deduplication_key=dedup_key,
            ),
            operation_key_or_id=op_key,
            arguments=mapped_args,
            http_client=http_client,
            resolver=resolver,
        )
        checked_at = timezone.now()

        if exec_result.status == AttemptStatus.REAUTH_REQUIRED:
            err_payload = {
                "attempt_id": exec_result.attempt_id,
                "code": "UPSTREAM_AUTH_REQUIRED",
                "http_status": exec_result.http_status,
                "message": exec_result.message,
                "operation_key": op_key,
                "trace_id": exec_result.trace_id,
            }
            _persist_run_transition(
                run,
                claim_token=claim_token,
                current_step=run.current_step,
                status=WorkflowRunStatus.REAUTH_REQUIRED,
                typed_state=dict(run.typed_state or {}),
                pending_prompt=None,
                pending_confirmation_id=None,
                upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                result_data=None,
                error_data=err_payload,
                last_checked_at=checked_at,
                next_check_after=None,
                check_attempts=next_attempt_num,
            )
            emitted_events.append(
                {
                    "type": "error",
                    "code": "UPSTREAM_AUTH_REQUIRED",
                    "message": exec_result.message,
                    "run_id": run.id,
                    "step_id": run.current_step,
                    "job_id": run.upstream_job_id,
                    "trace_id": exec_result.trace_id,
                }
            )
        elif not exec_result.ok:
            err_payload = {
                "attempt_id": exec_result.attempt_id,
                "code": exec_result.error_code,
                "http_status": exec_result.http_status,
                "message": exec_result.message,
                "operation_key": op_key,
                "trace_id": exec_result.trace_id,
            }
            _persist_run_transition(
                run,
                claim_token=claim_token,
                current_step=run.current_step,
                status=WorkflowRunStatus.FAILED,
                typed_state=dict(run.typed_state or {}),
                pending_prompt=None,
                pending_confirmation_id=None,
                upstream_job_id=decision.next_state.job_id or run.upstream_job_id,
                result_data=None,
                error_data=err_payload,
                last_checked_at=checked_at,
                next_check_after=None,
                check_attempts=next_attempt_num,
            )
            emitted_events.append(
                {
                    "type": "workflow.failed",
                    "code": exec_result.error_code,
                    "message": exec_result.message,
                    "run_id": run.id,
                    "step_id": run.current_step,
                    "job_id": run.upstream_job_id,
                }
            )
        else:
            next_decision = step_workflow(
                definition,
                decision.next_state,
                operation_result={"ok": True, "body": exec_result.data},
            )
            emitted_events.extend(next_decision.events)

            if next_decision.action == TransitionAction.WAIT_QUEUED:
                backoff_seconds = min(base_sec * (2**next_attempt_num), max_sec)
                next_check = checked_at + timedelta(seconds=backoff_seconds)
                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=next_decision.next_state.current_step,
                    status=WorkflowRunStatus.QUEUED,
                    typed_state=next_decision.next_state.state,
                    pending_prompt=None,
                    pending_confirmation_id=None,
                    upstream_job_id=next_decision.next_state.job_id
                    or run.upstream_job_id,
                    result_data=None,
                    error_data=None,
                    last_checked_at=checked_at,
                    next_check_after=next_check,
                    check_attempts=next_attempt_num,
                )
            else:
                _persist_run_transition(
                    run,
                    claim_token=claim_token,
                    current_step=next_decision.next_state.current_step,
                    status=next_decision.next_state.status.value,
                    typed_state=next_decision.next_state.state,
                    pending_prompt=None,
                    pending_confirmation_id=None,
                    upstream_job_id=next_decision.next_state.job_id
                    or run.upstream_job_id,
                    result_data=next_decision.next_state.result,
                    error_data=next_decision.next_state.error,
                    last_checked_at=checked_at,
                    next_check_after=None,
                    check_attempts=next_attempt_num,
                )
    finally:
        _release_run_claim(run.id, claim_token)

    refreshed = WorkflowRun.objects.select_related(
        "workflow_revision",
        "pending_confirmation",
    ).get(pk=run.id)
    return StatusCheckOutcome(
        run=refreshed,
        events=sanitize_for_audit(emitted_events, secrets_to_strip),
        checked=True,
    )
