"""Pure deterministic state-machine reducer and standalone trace runner."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

from chatbot_core.workflow.pointer import (
    BindingResolutionError,
    PointerResolutionError,
    resolve_binding,
    resolve_json_pointer,
)
from chatbot_core.workflow.types import (
    CallOperationStep,
    CheckJobStatusStep,
    CollectInputStep,
    ConfirmActionStep,
    FinishStep,
    RunState,
    RunStatus,
    TransitionAction,
    TransitionDecision,
    WorkflowDefinition,
    parse_workflow_definition,
)
from chatbot_core.workflow.validator import validate_workflow_definition

_TERMINAL_STATUSES = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}
)


def _extract_response_body(operation_result: dict[str, Any]) -> Any:
    """Support either wrapped {'ok': True, 'body': {...}} or raw JSON response dicts."""
    if "body" in operation_result and (
        "ok" in operation_result or "status_code" in operation_result
    ):
        return operation_result["body"]
    return operation_result


def _resolve_options_for_field(
    field_spec: dict[str, Any], state: dict[str, Any]
) -> Optional[list[dict[str, Any]]]:
    """Resolve selectable option items from workflow state into normalized {id, label} entries."""
    options_from = field_spec.get("options_from")
    if not options_from:
        return None

    raw_items = resolve_binding(options_from, state)
    if not isinstance(raw_items, list):
        return []

    id_key = str(field_spec.get("option_id_key") or "id")
    label_key = str(field_spec.get("option_label_key") or "name")
    resolved: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict) and id_key in item:
            resolved.append(
                {
                    "id": str(item[id_key]),
                    "label": str(item.get(label_key, item[id_key])),
                }
            )
    return resolved


def _match_single_option(
    raw_value: Any, options: list[dict[str, Any]], field_name: str
) -> tuple[Optional[str], Optional[str]]:
    """Match a user selection against allowed options by exact ID or unambiguous label."""
    candidate = str(raw_value).strip()
    if not candidate:
        return None, f"Field '{field_name}' selection cannot be empty."

    for opt in options:
        if opt["id"] == candidate:
            return opt["id"], None

    lowered = candidate.lower()
    label_matches = [opt for opt in options if opt["label"].strip().lower() == lowered]
    if len(label_matches) == 1:
        return label_matches[0]["id"], None
    if len(label_matches) > 1:
        ids = [opt["id"] for opt in label_matches]
        return None, (
            f"Ambiguous selection '{candidate}' for field '{field_name}' matches multiple options: {ids}. "
            "Select by exact ID."
        )

    allowed_ids = [opt["id"] for opt in options]
    return None, (
        f"Invalid selection '{candidate}' for field '{field_name}'. "
        f"Allowed option IDs: {allowed_ids}."
    )


def _check_primitive_type(value: Any, expected_type: str) -> bool:
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def _validate_collect_input(
    step: CollectInputStep,
    user_input: dict[str, Any],
    state: dict[str, Any],
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]]]:
    """Validate user_input against a CollectInputStep's fields and options."""
    validated_updates: dict[str, Any] = {}
    errors: list[str] = []
    prompt_fields: list[dict[str, Any]] = []

    for field_spec in step.fields:
        name = field_spec["name"]
        target_key = field_spec.get("target_key") or name
        field_type = field_spec.get("type", "string")
        required = bool(field_spec.get("required", True))
        multiple = bool(field_spec.get("multiple", False))
        options = _resolve_options_for_field(field_spec, state)

        field_summary: dict[str, Any] = {
            "description": field_spec.get("description", ""),
            "multiple": multiple,
            "name": name,
            "required": required,
            "type": field_type,
        }
        if options is not None:
            field_summary["options"] = options
        if "enum" in field_spec:
            field_summary["enum"] = field_spec["enum"]
        if "properties" in field_spec:
            field_summary["properties"] = field_spec["properties"]
        if "required_properties" in field_spec:
            field_summary["required_properties"] = field_spec["required_properties"]
        prompt_fields.append(field_summary)

        if name not in user_input or user_input[name] is None:
            if required:
                errors.append(f"Missing required field '{name}'.")
            continue

        raw_val = user_input[name]

        if options is not None:
            if multiple or field_type == "array":
                if not isinstance(raw_val, list):
                    errors.append(f"Field '{name}' must be a list of selections.")
                    continue
                min_items = field_spec.get("min_items", 1 if required else 0)
                if len(raw_val) < min_items:
                    errors.append(
                        f"Field '{name}' requires at least {min_items} selection(s)."
                    )
                    continue
                canonical_ids: list[str] = []
                for item in raw_val:
                    matched_id, err = _match_single_option(item, options, name)
                    if err:
                        errors.append(err)
                    elif matched_id is not None and matched_id not in canonical_ids:
                        canonical_ids.append(matched_id)
                validated_updates[target_key] = canonical_ids
            else:
                matched_id, err = _match_single_option(raw_val, options, name)
                if err:
                    errors.append(err)
                else:
                    validated_updates[target_key] = matched_id
            continue

        if not _check_primitive_type(raw_val, field_type):
            errors.append(
                f"Field '{name}' expected type '{field_type}', got {type(raw_val).__name__}."
            )
            continue

        if field_type == "string" and required and not raw_val.strip():
            errors.append(f"Field '{name}' cannot be empty.")
            continue

        if "enum" in field_spec and raw_val not in field_spec["enum"]:
            errors.append(
                f"Field '{name}' value {raw_val!r} is not in allowed values {field_spec['enum']}."
            )
            continue

        if field_type == "object":
            req_props = field_spec.get("required_properties") or []
            prop_schemas = field_spec.get("properties") or {}
            for req_prop in req_props:
                if req_prop not in raw_val or raw_val[req_prop] in (None, ""):
                    errors.append(f"Field '{name}.{req_prop}' is required.")
            for prop_key, prop_val in raw_val.items():
                if prop_key in prop_schemas:
                    expected_sub_type = prop_schemas[prop_key].get("type")
                    if expected_sub_type and not _check_primitive_type(
                        prop_val, expected_sub_type
                    ):
                        errors.append(
                            f"Field '{name}.{prop_key}' expected type '{expected_sub_type}'."
                        )

        validated_updates[target_key] = raw_val

    return validated_updates, errors, prompt_fields


def _build_collect_prompt(
    step: CollectInputStep, state: dict[str, Any]
) -> dict[str, Any]:
    """Build the UI prompt payload for a CollectInputStep."""
    fields_payload: list[dict[str, Any]] = []
    for field_spec in step.fields:
        entry: dict[str, Any] = {
            "description": field_spec.get("description", ""),
            "multiple": bool(field_spec.get("multiple", False)),
            "name": field_spec["name"],
            "required": bool(field_spec.get("required", True)),
            "type": field_spec.get("type", "string"),
        }
        options = _resolve_options_for_field(field_spec, state)
        if options is not None:
            entry["options"] = options
        if "enum" in field_spec:
            entry["enum"] = field_spec["enum"]
        if "properties" in field_spec:
            entry["properties"] = field_spec["properties"]
        if "required_properties" in field_spec:
            entry["required_properties"] = field_spec["required_properties"]
        fields_payload.append(entry)

    return {
        "fields": fields_payload,
        "prompt": step.prompt,
        "step_id": step.step_id,
    }


def _fail_decision(
    *,
    current_step: str,
    state: dict[str, Any],
    code: str,
    message: str,
    events: list[dict[str, Any]],
    auto_transitions_used: int,
    job_id: Optional[str] = None,
) -> TransitionDecision:
    error_obj = {"code": code, "message": message}
    fail_event: dict[str, Any] = {
        "code": code,
        "message": message,
        "step_id": current_step,
        "type": "workflow.failed",
    }
    if job_id is not None:
        fail_event["job_id"] = job_id
    return TransitionDecision(
        next_state=RunState(
            current_step=current_step,
            status=RunStatus.FAILED,
            state=dict(state),
            pending_prompt=None,
            pending_confirmation=None,
            job_id=job_id,
            result=None,
            error=error_obj,
        ),
        action=TransitionAction.FAIL,
        events=events + [fail_event],
        end_turn=True,
        auto_transitions_used=auto_transitions_used,
    )


def step_workflow(
    definition: WorkflowDefinition,
    run_state: RunState,
    *,
    user_input: Optional[dict[str, Any]] = None,
    operation_result: Optional[dict[str, Any]] = None,
    confirmation_decision: Optional[str] = None,
    auto_transitions_used: int = 0,
) -> TransitionDecision:
    """Advance the workflow deterministically from run_state without performing I/O."""
    if run_state.status in _TERMINAL_STATUSES:
        terminal_action = (
            TransitionAction.FAIL
            if run_state.status == RunStatus.FAILED
            else TransitionAction.FINISH
        )
        return TransitionDecision(
            next_state=run_state,
            action=terminal_action,
            events=[],
            end_turn=True,
            auto_transitions_used=auto_transitions_used,
        )

    current_step_id = run_state.current_step
    state_data = dict(run_state.state)
    job_id = run_state.job_id
    events: list[dict[str, Any]] = []
    transitions = auto_transitions_used

    curr_user_input = user_input
    curr_operation_result = operation_result
    curr_confirmation = confirmation_decision

    while True:
        if transitions >= definition.max_auto_transitions:
            return _fail_decision(
                current_step=current_step_id,
                state=state_data,
                code="max_auto_transitions_exceeded",
                message=(
                    f"Workflow exceeded max_auto_transitions limit "
                    f"({definition.max_auto_transitions})."
                ),
                events=events,
                auto_transitions_used=transitions,
                job_id=job_id,
            )

        step = definition.steps.get(current_step_id)
        if step is None:
            return _fail_decision(
                current_step=current_step_id,
                state=state_data,
                code="unknown_step",
                message=f"Workflow references unknown step '{current_step_id}'.",
                events=events,
                auto_transitions_used=transitions,
                job_id=job_id,
            )

        if isinstance(step, CallOperationStep):
            if curr_operation_result is None:
                try:
                    mapped_args = resolve_binding(step.input_bindings, state_data)
                except BindingResolutionError as exc:
                    return _fail_decision(
                        current_step=current_step_id,
                        state=state_data,
                        code="binding_resolution_error",
                        message=str(exc),
                        events=events,
                        auto_transitions_used=transitions,
                        job_id=job_id,
                    )

                events.append(
                    {
                        "operation_key": step.operation_key,
                        "step_id": step.step_id,
                        "type": "workflow.operation_requested",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.RUNNING,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.CALL_OPERATION,
                    operation_key=step.operation_key,
                    mapped_arguments=mapped_args,
                    events=events,
                    end_turn=False,
                    auto_transitions_used=transitions,
                )

            if curr_operation_result.get("ok") is False:
                err_msg = str(
                    curr_operation_result.get("error") or "Upstream operation failed."
                )
                if step.on_error:
                    state_data["last_error"] = err_msg
                    events.append(
                        {
                            "error": err_msg,
                            "next_step": step.on_error,
                            "step_id": step.step_id,
                            "type": "workflow.operation_error",
                        }
                    )
                    current_step_id = step.on_error
                    curr_operation_result = None
                    transitions += 1
                    continue
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="operation_failed",
                    message=err_msg,
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            response_doc = _extract_response_body(curr_operation_result)
            try:
                for state_key, pointer in step.output_mappings.items():
                    state_data[state_key] = resolve_json_pointer(response_doc, pointer)
            except PointerResolutionError as exc:
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="output_mapping_error",
                    message=str(exc),
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            events.append(
                {
                    "next_step": step.next_step,
                    "step_id": step.step_id,
                    "type": "workflow.step_completed",
                }
            )
            current_step_id = step.next_step
            curr_operation_result = None
            transitions += 1
            continue

        if isinstance(step, CollectInputStep):
            if curr_user_input is None:
                try:
                    prompt_payload = _build_collect_prompt(step, state_data)
                except BindingResolutionError as exc:
                    return _fail_decision(
                        current_step=current_step_id,
                        state=state_data,
                        code="binding_resolution_error",
                        message=str(exc),
                        events=events,
                        auto_transitions_used=transitions,
                        job_id=job_id,
                    )
                events.append(
                    {
                        "fields": prompt_payload["fields"],
                        "prompt": step.prompt,
                        "step_id": step.step_id,
                        "type": "workflow.input_required",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.WAITING_INPUT,
                        state=state_data,
                        pending_prompt=prompt_payload,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.WAIT_INPUT,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            updates, validation_errors, prompt_fields = _validate_collect_input(
                step, curr_user_input, state_data
            )
            if validation_errors:
                prompt_payload = {
                    "fields": prompt_fields,
                    "prompt": step.prompt,
                    "step_id": step.step_id,
                    "validation_errors": validation_errors,
                }
                events.append(
                    {
                        "fields": prompt_fields,
                        "prompt": step.prompt,
                        "step_id": step.step_id,
                        "type": "workflow.input_required",
                        "validation_errors": validation_errors,
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.WAITING_INPUT,
                        state=state_data,
                        pending_prompt=prompt_payload,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.WAIT_INPUT,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            state_data.update(updates)
            events.append(
                {
                    "next_step": step.next_step,
                    "step_id": step.step_id,
                    "type": "workflow.step_completed",
                }
            )
            current_step_id = step.next_step
            curr_user_input = None
            transitions += 1
            continue

        if isinstance(step, ConfirmActionStep):
            try:
                resolved_summary = resolve_binding(step.summary_bindings, state_data)
            except BindingResolutionError as exc:
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="binding_resolution_error",
                    message=str(exc),
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            confirmation_payload = {
                "operation_key": step.operation_key,
                "prompt": step.prompt,
                "step_id": step.step_id,
                "summary": resolved_summary,
            }

            if curr_confirmation is None:
                events.append(
                    {
                        "operation_key": step.operation_key,
                        "prompt": step.prompt,
                        "step_id": step.step_id,
                        "summary": resolved_summary,
                        "type": "workflow.confirmation_required",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.WAITING_CONFIRMATION,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=confirmation_payload,
                        job_id=job_id,
                    ),
                    action=TransitionAction.WAIT_CONFIRMATION,
                    operation_key=step.operation_key,
                    mapped_arguments=resolved_summary,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            normalized_decision = curr_confirmation.strip().lower()
            if normalized_decision == "confirm":
                events.append(
                    {
                        "next_step": step.on_confirmed,
                        "step_id": step.step_id,
                        "type": "workflow.confirmation_accepted",
                    }
                )
                current_step_id = step.on_confirmed
                curr_confirmation = None
                transitions += 1
                continue

            if normalized_decision == "cancel":
                if step.on_cancelled:
                    events.append(
                        {
                            "next_step": step.on_cancelled,
                            "step_id": step.step_id,
                            "type": "workflow.confirmation_cancelled",
                        }
                    )
                    current_step_id = step.on_cancelled
                    curr_confirmation = None
                    transitions += 1
                    continue
                events.append(
                    {
                        "step_id": step.step_id,
                        "type": "workflow.cancelled",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.CANCELLED,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.FINISH,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            invalid_msg = (
                f"Invalid confirmation decision '{curr_confirmation}'. "
                "Respond with 'confirm' or 'cancel'."
            )
            confirmation_payload["validation_errors"] = [invalid_msg]
            events.append(
                {
                    "operation_key": step.operation_key,
                    "prompt": step.prompt,
                    "step_id": step.step_id,
                    "summary": resolved_summary,
                    "type": "workflow.confirmation_required",
                    "validation_errors": [invalid_msg],
                }
            )
            return TransitionDecision(
                next_state=RunState(
                    current_step=current_step_id,
                    status=RunStatus.WAITING_CONFIRMATION,
                    state=state_data,
                    pending_prompt=None,
                    pending_confirmation=confirmation_payload,
                    job_id=job_id,
                ),
                action=TransitionAction.WAIT_CONFIRMATION,
                operation_key=step.operation_key,
                mapped_arguments=resolved_summary,
                events=events,
                end_turn=True,
                auto_transitions_used=transitions,
            )

        if isinstance(step, CheckJobStatusStep):
            try:
                resolved_job_id = str(resolve_binding(step.job_id_binding, state_data))
            except BindingResolutionError as exc:
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="binding_resolution_error",
                    message=str(exc),
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )
            job_id = resolved_job_id

            if curr_operation_result is None:
                try:
                    mapped_args = resolve_binding(step.input_bindings, state_data)
                except BindingResolutionError as exc:
                    return _fail_decision(
                        current_step=current_step_id,
                        state=state_data,
                        code="binding_resolution_error",
                        message=str(exc),
                        events=events,
                        auto_transitions_used=transitions,
                        job_id=job_id,
                    )
                events.append(
                    {
                        "job_id": job_id,
                        "operation_key": step.operation_key,
                        "step_id": step.step_id,
                        "type": "workflow.status_check_requested",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.RUNNING,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.CHECK_JOB_STATUS,
                    operation_key=step.operation_key,
                    mapped_arguments=mapped_args,
                    events=events,
                    end_turn=False,
                    auto_transitions_used=transitions,
                )

            response_doc = _extract_response_body(curr_operation_result)
            try:
                raw_status = resolve_json_pointer(response_doc, step.status_pointer)
            except PointerResolutionError as exc:
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="status_pointer_error",
                    message=str(exc),
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            status_str = str(raw_status)
            if status_str in step.pending_statuses:
                target_pending_step = step.on_pending or current_step_id
                events.append(
                    {
                        "job_id": job_id,
                        "job_status": status_str,
                        "step_id": step.step_id,
                        "type": "workflow.queued",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=target_pending_step,
                        status=RunStatus.QUEUED,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=None,
                        job_id=job_id,
                    ),
                    action=TransitionAction.WAIT_QUEUED,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            if status_str in step.ready_statuses:
                try:
                    for state_key, pointer in step.result_mappings.items():
                        state_data[state_key] = resolve_json_pointer(
                            response_doc, pointer
                        )
                except PointerResolutionError as exc:
                    return _fail_decision(
                        current_step=current_step_id,
                        state=state_data,
                        code="result_mapping_error",
                        message=str(exc),
                        events=events,
                        auto_transitions_used=transitions,
                        job_id=job_id,
                    )
                events.append(
                    {
                        "job_id": job_id,
                        "job_status": status_str,
                        "next_step": step.on_ready,
                        "step_id": step.step_id,
                        "type": "workflow.job_ready",
                    }
                )
                current_step_id = step.on_ready
                curr_operation_result = None
                transitions += 1
                continue

            if status_str in step.failed_statuses:
                reason = "Upstream job failed."
                if step.error_pointer:
                    try:
                        extracted = resolve_json_pointer(
                            response_doc, step.error_pointer
                        )
                        if extracted is not None and str(extracted).strip():
                            reason = str(extracted).strip()
                    except PointerResolutionError:
                        pass
                state_data["job_error"] = reason
                if step.on_failed:
                    events.append(
                        {
                            "job_id": job_id,
                            "job_status": status_str,
                            "next_step": step.on_failed,
                            "reason": reason,
                            "step_id": step.step_id,
                            "type": "workflow.job_failed",
                        }
                    )
                    current_step_id = step.on_failed
                    curr_operation_result = None
                    transitions += 1
                    continue
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="job_failed",
                    message=reason,
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            return _fail_decision(
                current_step=current_step_id,
                state=state_data,
                code="unknown_job_status",
                message=f"Unexpected upstream job status '{status_str}'.",
                events=events,
                auto_transitions_used=transitions,
                job_id=job_id,
            )

        if isinstance(step, FinishStep):
            try:
                result_data = resolve_binding(step.result_bindings, state_data)
            except BindingResolutionError as exc:
                return _fail_decision(
                    current_step=current_step_id,
                    state=state_data,
                    code="binding_resolution_error",
                    message=str(exc),
                    events=events,
                    auto_transitions_used=transitions,
                    job_id=job_id,
                )

            if step.outcome == "failed":
                error_obj = {
                    "code": "workflow_failed",
                    "message": step.message or "Workflow failed.",
                }
                events.append(
                    {
                        "message": step.message,
                        "result": result_data,
                        "step_id": step.step_id,
                        "type": "workflow.failed",
                    }
                )
                return TransitionDecision(
                    next_state=RunState(
                        current_step=current_step_id,
                        status=RunStatus.FAILED,
                        state=state_data,
                        pending_prompt=None,
                        pending_confirmation=None,
                        job_id=job_id,
                        result=result_data,
                        error=error_obj,
                    ),
                    action=TransitionAction.FAIL,
                    events=events,
                    end_turn=True,
                    auto_transitions_used=transitions,
                )

            events.append(
                {
                    "message": step.message,
                    "result": result_data,
                    "step_id": step.step_id,
                    "type": "workflow.completed",
                }
            )
            return TransitionDecision(
                next_state=RunState(
                    current_step=current_step_id,
                    status=RunStatus.COMPLETED,
                    state=state_data,
                    pending_prompt=None,
                    pending_confirmation=None,
                    job_id=job_id,
                    result=result_data,
                    error=None,
                ),
                action=TransitionAction.FINISH,
                events=events,
                end_turn=True,
                auto_transitions_used=transitions,
            )


def replay_golden_trace(
    definition: WorkflowDefinition, trace: dict[str, Any]
) -> list[TransitionDecision]:
    """Replay a deterministic golden trace and assert every expected transition matches."""
    report = validate_workflow_definition(definition)
    if not report.valid:
        raise ValueError(
            f"Workflow failed static validation: {[e.to_dict() for e in report.errors]}"
        )

    run_state = RunState(
        current_step=definition.start_step,
        status=RunStatus.RUNNING,
        state=dict(trace.get("initial_state") or {}),
    )
    decisions: list[TransitionDecision] = []
    auto_used = 0

    for idx, step_entry in enumerate(trace.get("steps") or []):
        if step_entry.get("new_turn", False):
            auto_used = 0

        decision = step_workflow(
            definition,
            run_state,
            user_input=step_entry.get("user_input"),
            operation_result=step_entry.get("operation_result"),
            confirmation_decision=step_entry.get("confirmation_decision"),
            auto_transitions_used=auto_used,
        )
        expected = step_entry.get("expected") or {}

        if "action" in expected and decision.action.value != expected["action"]:
            raise AssertionError(
                f"Trace step {idx} action mismatch: expected {expected['action']!r}, got {decision.action.value!r}"
            )
        if (
            "status" in expected
            and decision.next_state.status.value != expected["status"]
        ):
            raise AssertionError(
                f"Trace step {idx} status mismatch: expected {expected['status']!r}, got {decision.next_state.status.value!r}"
            )
        if (
            "current_step" in expected
            and decision.next_state.current_step != expected["current_step"]
        ):
            raise AssertionError(
                f"Trace step {idx} current_step mismatch: expected {expected['current_step']!r}, got {decision.next_state.current_step!r}"
            )
        if (
            "operation_key" in expected
            and decision.operation_key != expected["operation_key"]
        ):
            raise AssertionError(
                f"Trace step {idx} operation_key mismatch: expected {expected['operation_key']!r}, got {decision.operation_key!r}"
            )
        if (
            "mapped_arguments" in expected
            and decision.mapped_arguments != expected["mapped_arguments"]
        ):
            raise AssertionError(
                f"Trace step {idx} mapped_arguments mismatch: expected {expected['mapped_arguments']!r}, got {decision.mapped_arguments!r}"
            )
        if "end_turn" in expected and decision.end_turn != expected["end_turn"]:
            raise AssertionError(
                f"Trace step {idx} end_turn mismatch: expected {expected['end_turn']!r}, got {decision.end_turn!r}"
            )
        if "job_id" in expected and decision.next_state.job_id != expected["job_id"]:
            raise AssertionError(
                f"Trace step {idx} job_id mismatch: expected {expected['job_id']!r}, got {decision.next_state.job_id!r}"
            )
        if "result" in expected and decision.next_state.result != expected["result"]:
            raise AssertionError(
                f"Trace step {idx} result mismatch: expected {expected['result']!r}, got {decision.next_state.result!r}"
            )
        if "event_types" in expected:
            actual_types = [ev["type"] for ev in decision.events]
            if actual_types != expected["event_types"]:
                raise AssertionError(
                    f"Trace step {idx} event_types mismatch: expected {expected['event_types']!r}, got {actual_types!r}"
                )

        decisions.append(decision)
        run_state = decision.next_state
        auto_used = 0 if decision.end_turn else decision.auto_transitions_used

    return decisions


def _main(argv: list[str]) -> int:
    """CLI entrypoint: python -m chatbot_core.workflow.reducer <workflow_json> <trace_json>."""
    if len(argv) < 3:
        sys.stderr.write(
            "Usage: python -m chatbot_core.workflow.reducer <workflow_json> <trace_json>\n"
        )
        return 2

    workflow_path = Path(argv[1])
    trace_path = Path(argv[2])
    if not workflow_path.is_file():
        sys.stderr.write(f"Error: workflow file not found: {workflow_path}\n")
        return 1
    if not trace_path.is_file():
        sys.stderr.write(f"Error: trace file not found: {trace_path}\n")
        return 1

    try:
        raw_workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
        raw_trace = json.loads(trace_path.read_text(encoding="utf-8"))
        definition = parse_workflow_definition(raw_workflow)
        decisions = replay_golden_trace(definition, raw_trace)
    except Exception as exc:
        sys.stderr.write(f"Replay failed: {exc}\n")
        return 1

    summary = {
        "final_result": decisions[-1].next_state.result if decisions else None,
        "final_status": (
            decisions[-1].next_state.status.value if decisions else "none"
        ),
        "steps_replayed": len(decisions),
        "workflow_key": definition.workflow_key,
    }
    sys.stdout.write(json.dumps(summary, sort_keys=True, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
