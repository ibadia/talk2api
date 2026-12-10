"""Publish-time static validator for declarative JSON workflow graphs."""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Optional

from chatbot_core.importer.types import SupportStatus, ToolDescriptor
from chatbot_core.workflow.pointer import (
    BindingResolutionError,
    PointerResolutionError,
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
    ValidationIssue,
    ValidationReport,
    WorkflowDefinition,
    WorkflowStep,
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ALLOWED_FIELD_TYPES = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)


def _step_targets(step: WorkflowStep) -> list[tuple[str, str]]:
    """Return list of (field_name, target_step_id) transitions declared on a step."""
    targets: list[tuple[str, str]] = []
    if isinstance(step, CallOperationStep):
        targets.append(("next_step", step.next_step))
        if step.on_error is not None:
            targets.append(("on_error", step.on_error))
    elif isinstance(step, CollectInputStep):
        targets.append(("next_step", step.next_step))
    elif isinstance(step, ConfirmActionStep):
        targets.append(("on_confirmed", step.on_confirmed))
        if step.on_cancelled is not None:
            targets.append(("on_cancelled", step.on_cancelled))
    elif isinstance(step, CheckJobStatusStep):
        targets.append(("on_ready", step.on_ready))
        if step.on_pending is not None:
            targets.append(("on_pending", step.on_pending))
        if step.on_failed is not None:
            targets.append(("on_failed", step.on_failed))
    return targets


def _validate_operation_bindings(
    *,
    step_path: str,
    operation_key: str,
    input_bindings: dict[str, Any],
    granted_operations: dict[str, ToolDescriptor],
    errors: list[ValidationIssue],
    check_required_inputs: bool = True,
) -> None:
    """Validate that an operation is granted, supported, and its required inputs are bound."""
    descriptor = granted_operations.get(operation_key)
    if descriptor is None:
        errors.append(
            ValidationIssue(
                code="operation_not_granted",
                path=f"{step_path}.operation_key",
                message=f"Operation '{operation_key}' is not granted to this assistant.",
            )
        )
        return

    if descriptor.support_status != SupportStatus.SUPPORTED:
        errors.append(
            ValidationIssue(
                code="operation_unsupported",
                path=f"{step_path}.operation_key",
                message=(
                    f"Operation '{operation_key}' is unsupported: "
                    f"{descriptor.support_reason or 'unknown reason'}."
                ),
            )
        )
        return

    if not check_required_inputs:
        return

    arg_schema = descriptor.argument_schema or {}
    allowed_groups = set((arg_schema.get("properties") or {}).keys())
    required_groups = set(arg_schema.get("required") or [])

    for group_name in sorted(input_bindings.keys()):
        if group_name not in allowed_groups:
            errors.append(
                ValidationIssue(
                    code="unknown_input_group",
                    path=f"{step_path}.input_bindings.{group_name}",
                    message=(
                        f"Input group '{group_name}' is not accepted by '{operation_key}' "
                        f"(allowed: {sorted(allowed_groups)})."
                    ),
                )
            )

    for req_group in sorted(required_groups):
        if req_group not in input_bindings:
            errors.append(
                ValidationIssue(
                    code="missing_required_input_group",
                    path=f"{step_path}.input_bindings",
                    message=(
                        f"Operation '{operation_key}' requires input group '{req_group}'."
                    ),
                )
            )
            continue

        group_schema = (arg_schema.get("properties") or {}).get(req_group) or {}
        group_required = group_schema.get("required") or []
        bound_group_val = input_bindings.get(req_group)
        if isinstance(bound_group_val, dict) and list(bound_group_val.keys()) != [
            "$ref"
        ]:
            for req_field in group_required:
                if req_field not in bound_group_val:
                    errors.append(
                        ValidationIssue(
                            code="missing_required_input_field",
                            path=f"{step_path}.input_bindings.{req_group}",
                            message=(
                                f"Operation '{operation_key}' requires field '{req_field}' "
                                f"in '{req_group}'."
                            ),
                        )
                    )


def _validate_pointer_map(
    *,
    mapping: dict[str, str],
    base_path: str,
    errors: list[ValidationIssue],
) -> None:
    """Validate state_key -> RFC 6901 JSON Pointer dictionaries."""
    for state_key, pointer in mapping.items():
        if (
            not isinstance(state_key, str)
            or not _IDENTIFIER_RE.match(state_key)
            or state_key.startswith("__")
        ):
            errors.append(
                ValidationIssue(
                    code="invalid_state_key",
                    path=f"{base_path}.{state_key}",
                    message=f"Invalid target state key '{state_key}'.",
                )
            )
        try:
            validate_json_pointer(pointer)
        except PointerResolutionError as exc:
            errors.append(
                ValidationIssue(
                    code="invalid_json_pointer",
                    path=f"{base_path}.{state_key}",
                    message=str(exc),
                )
            )


def _validate_binding_tree(
    *,
    value: Any,
    path: str,
    errors: list[ValidationIssue],
    require_ref: bool = False,
    allowed_prefixes: Optional[tuple[str, ...]] = None,
) -> None:
    """Validate binding expressions and append structured errors on failure."""
    try:
        validate_binding_value(
            value, require_ref=require_ref, allowed_prefixes=allowed_prefixes
        )
    except BindingResolutionError as exc:
        errors.append(
            ValidationIssue(
                code="invalid_binding",
                path=path,
                message=str(exc),
            )
        )


def validate_workflow_definition(
    definition: WorkflowDefinition,
    granted_operations: Optional[dict[str, ToolDescriptor]] = None,
) -> ValidationReport:
    """Statically validate workflow schema, bindings, grants, status enums, and graph reachability."""
    errors: list[ValidationIssue] = []

    if definition.format_version != WORKFLOW_FORMAT_VERSION:
        errors.append(
            ValidationIssue(
                code="invalid_format_version",
                path="format_version",
                message=(
                    f"Unsupported workflow format_version '{definition.format_version}'. "
                    f"Expected '{WORKFLOW_FORMAT_VERSION}'."
                ),
            )
        )

    if not definition.workflow_key.strip():
        errors.append(
            ValidationIssue(
                code="missing_workflow_key",
                path="workflow_key",
                message="Workflow 'workflow_key' must be a non-empty string.",
            )
        )

    if definition.max_auto_transitions < 1:
        errors.append(
            ValidationIssue(
                code="invalid_max_auto_transitions",
                path="max_auto_transitions",
                message="'max_auto_transitions' must be at least 1.",
            )
        )

    if not definition.steps:
        errors.append(
            ValidationIssue(
                code="empty_steps",
                path="steps",
                message="Workflow must define at least one step.",
            )
        )

    if not definition.start_step or definition.start_step not in definition.steps:
        errors.append(
            ValidationIssue(
                code="invalid_start_step",
                path="start_step",
                message=f"Start step '{definition.start_step}' does not exist in workflow steps.",
            )
        )

    # Validate each step's targets, fields, bindings, enums, and operation grants.
    for step_id, step in definition.steps.items():
        step_path = f"steps.{step_id}"

        for target_field, target_step_id in _step_targets(step):
            if not target_step_id or target_step_id not in definition.steps:
                errors.append(
                    ValidationIssue(
                        code="missing_transition_target",
                        path=f"{step_path}.{target_field}",
                        message=(
                            f"Transition '{target_field}' references unknown step '{target_step_id}'."
                        ),
                    )
                )

        if isinstance(step, CallOperationStep):
            if not step.operation_key.strip():
                errors.append(
                    ValidationIssue(
                        code="missing_operation_key",
                        path=f"{step_path}.operation_key",
                        message="call_operation step requires a non-empty 'operation_key'.",
                    )
                )
            _validate_binding_tree(
                value=step.input_bindings,
                path=f"{step_path}.input_bindings",
                errors=errors,
            )
            _validate_pointer_map(
                mapping=step.output_mappings,
                base_path=f"{step_path}.output_mappings",
                errors=errors,
            )
            if granted_operations is not None and step.operation_key.strip():
                _validate_operation_bindings(
                    step_path=step_path,
                    operation_key=step.operation_key,
                    input_bindings=step.input_bindings,
                    granted_operations=granted_operations,
                    errors=errors,
                )

        elif isinstance(step, CollectInputStep):
            if not step.prompt.strip():
                errors.append(
                    ValidationIssue(
                        code="missing_prompt",
                        path=f"{step_path}.prompt",
                        message="collect_input step requires a non-empty 'prompt'.",
                    )
                )
            if not step.fields:
                errors.append(
                    ValidationIssue(
                        code="empty_fields",
                        path=f"{step_path}.fields",
                        message="collect_input step must define at least one field.",
                    )
                )
            seen_names: set[str] = set()
            for idx, field_spec in enumerate(step.fields):
                field_path = f"{step_path}.fields[{idx}]"
                field_name = field_spec.get("name")
                if (
                    not isinstance(field_name, str)
                    or not _IDENTIFIER_RE.match(field_name)
                    or field_name.startswith("__")
                ):
                    errors.append(
                        ValidationIssue(
                            code="invalid_field_name",
                            path=f"{field_path}.name",
                            message=f"Invalid collect_input field name '{field_name}'.",
                        )
                    )
                elif field_name in seen_names:
                    errors.append(
                        ValidationIssue(
                            code="duplicate_field_name",
                            path=f"{field_path}.name",
                            message=f"Duplicate field name '{field_name}' in step '{step_id}'.",
                        )
                    )
                else:
                    seen_names.add(field_name)

                field_type = field_spec.get("type", "string")
                if field_type not in _ALLOWED_FIELD_TYPES:
                    errors.append(
                        ValidationIssue(
                            code="invalid_field_type",
                            path=f"{field_path}.type",
                            message=f"Unsupported field type '{field_type}'.",
                        )
                    )

                options_from = field_spec.get("options_from")
                if options_from is not None:
                    _validate_binding_tree(
                        value=options_from,
                        path=f"{field_path}.options_from",
                        errors=errors,
                        require_ref=True,
                        allowed_prefixes=("state",),
                    )

        elif isinstance(step, ConfirmActionStep):
            if not step.prompt.strip():
                errors.append(
                    ValidationIssue(
                        code="missing_prompt",
                        path=f"{step_path}.prompt",
                        message="confirm_action step requires a non-empty 'prompt'.",
                    )
                )
            _validate_binding_tree(
                value=step.summary_bindings,
                path=f"{step_path}.summary_bindings",
                errors=errors,
            )
            if granted_operations is not None and step.operation_key:
                _validate_operation_bindings(
                    step_path=step_path,
                    operation_key=step.operation_key,
                    input_bindings={},
                    granted_operations=granted_operations,
                    errors=errors,
                    check_required_inputs=False,
                )

        elif isinstance(step, CheckJobStatusStep):
            if not step.operation_key.strip():
                errors.append(
                    ValidationIssue(
                        code="missing_operation_key",
                        path=f"{step_path}.operation_key",
                        message="check_job_status step requires a non-empty 'operation_key'.",
                    )
                )
            _validate_binding_tree(
                value=step.job_id_binding,
                path=f"{step_path}.job_id_binding",
                errors=errors,
                require_ref=True,
                allowed_prefixes=("state", "input"),
            )
            _validate_binding_tree(
                value=step.input_bindings,
                path=f"{step_path}.input_bindings",
                errors=errors,
            )
            try:
                validate_json_pointer(step.status_pointer)
            except PointerResolutionError as exc:
                errors.append(
                    ValidationIssue(
                        code="invalid_json_pointer",
                        path=f"{step_path}.status_pointer",
                        message=str(exc),
                    )
                )
            if step.error_pointer is not None:
                try:
                    validate_json_pointer(step.error_pointer)
                except PointerResolutionError as exc:
                    errors.append(
                        ValidationIssue(
                            code="invalid_json_pointer",
                            path=f"{step_path}.error_pointer",
                            message=str(exc),
                        )
                    )
            _validate_pointer_map(
                mapping=step.result_mappings,
                base_path=f"{step_path}.result_mappings",
                errors=errors,
            )

            # Validate pending/ready/failed status enum sets are non-empty and disjoint.
            enum_buckets = {
                "pending_statuses": step.pending_statuses,
                "ready_statuses": step.ready_statuses,
                "failed_statuses": step.failed_statuses,
            }
            normalized_sets: dict[str, set[str]] = {}
            for bucket_name, values in enum_buckets.items():
                cleaned = [v for v in values if isinstance(v, str) and v.strip() != ""]
                if not cleaned or len(cleaned) != len(values):
                    errors.append(
                        ValidationIssue(
                            code="invalid_status_enum_list",
                            path=f"{step_path}.{bucket_name}",
                            message=f"'{bucket_name}' must be a non-empty list of non-empty strings.",
                        )
                    )
                normalized_sets[bucket_name] = set(cleaned)

            bucket_pairs = (
                ("pending_statuses", "ready_statuses"),
                ("pending_statuses", "failed_statuses"),
                ("ready_statuses", "failed_statuses"),
            )
            for left, right in bucket_pairs:
                overlap = sorted(normalized_sets[left] & normalized_sets[right])
                if overlap:
                    errors.append(
                        ValidationIssue(
                            code="overlapping_status_enums",
                            path=f"{step_path}",
                            message=(
                                f"Status values {overlap} appear in both '{left}' and '{right}'."
                            ),
                        )
                    )

            if granted_operations is not None and step.operation_key.strip():
                _validate_operation_bindings(
                    step_path=step_path,
                    operation_key=step.operation_key,
                    input_bindings=step.input_bindings,
                    granted_operations=granted_operations,
                    errors=errors,
                )

        elif isinstance(step, FinishStep):
            if step.outcome not in ("completed", "failed"):
                errors.append(
                    ValidationIssue(
                        code="invalid_finish_outcome",
                        path=f"{step_path}.outcome",
                        message=f"Finish step outcome '{step.outcome}' must be 'completed' or 'failed'.",
                    )
                )
            _validate_binding_tree(
                value=step.result_bindings,
                path=f"{step_path}.result_bindings",
                errors=errors,
            )

    # Graph reachability and terminal finish check from start_step.
    if definition.start_step in definition.steps:
        reachable: set[str] = set()
        queue: deque[str] = deque([definition.start_step])
        while queue:
            curr = queue.popleft()
            if curr in reachable:
                continue
            reachable.add(curr)
            curr_step = definition.steps[curr]
            for _field, target in _step_targets(curr_step):
                if target in definition.steps and target not in reachable:
                    queue.append(target)

        for step_id in sorted(definition.steps.keys()):
            if step_id not in reachable:
                errors.append(
                    ValidationIssue(
                        code="unreachable_step",
                        path=f"steps.{step_id}",
                        message=f"Step '{step_id}' is not reachable from start_step '{definition.start_step}'.",
                    )
                )

        reachable_finishes = [
            step_id
            for step_id in reachable
            if isinstance(definition.steps[step_id], FinishStep)
        ]
        if not reachable_finishes:
            errors.append(
                ValidationIssue(
                    code="no_terminal_finish",
                    path="steps",
                    message=f"No terminal 'finish' step is reachable from start_step '{definition.start_step}'.",
                )
            )

    return ValidationReport(valid=len(errors) == 0, errors=errors)


def extract_referenced_operation_keys(definition: WorkflowDefinition) -> list[str]:
    """Return sorted unique operation_keys referenced across all workflow steps."""
    keys: set[str] = set()
    for step in definition.steps.values():
        if isinstance(step, (CallOperationStep, CheckJobStatusStep)):
            if step.operation_key.strip():
                keys.add(step.operation_key.strip())
        elif isinstance(step, ConfirmActionStep) and step.operation_key:
            if step.operation_key.strip():
                keys.add(step.operation_key.strip())
    return sorted(keys)
