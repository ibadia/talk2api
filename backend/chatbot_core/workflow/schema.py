"""Machine-readable JSON Schema generator for declarative format_version 1.0 workflows."""

from __future__ import annotations

import json
import sys
from typing import Any

from chatbot_core.workflow.types import WORKFLOW_FORMAT_VERSION, StepKind
from chatbot_core.workflow.validator import _ALLOWED_FIELD_TYPES, _IDENTIFIER_RE


def export_workflow_json_schema() -> dict[str, Any]:
    """Return a Draft 2020-12 JSON Schema derived from typed workflow definitions."""
    identifier_pattern = _IDENTIFIER_RE.pattern
    allowed_field_types = sorted(_ALLOWED_FIELD_TYPES)

    field_spec_schema: dict[str, Any] = {
        "type": "object",
        "required": ["name"],
        "properties": {
            "name": {"type": "string", "pattern": identifier_pattern},
            "type": {
                "type": "string",
                "enum": allowed_field_types,
                "default": "string",
            },
            "required": {"type": "boolean"},
            "description": {"type": "string"},
            "enum": {"type": "array"},
            "options_from": {"type": "string", "pattern": r"^state\."},
            "option_id_key": {"type": "string"},
            "option_label_key": {"type": "string"},
            "multiple": {"type": "boolean"},
            "min_items": {"type": "integer", "minimum": 0},
            "properties": {"type": "object"},
            "required_properties": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "additionalProperties": False,
    }

    call_operation_schema: dict[str, Any] = {
        "type": "object",
        "required": ["kind", "operation_key", "next_step"],
        "properties": {
            "kind": {"const": StepKind.CALL_OPERATION.value},
            "operation_key": {"type": "string", "minLength": 1},
            "input_bindings": {"type": "object"},
            "output_mappings": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            },
            "next_step": {"type": "string", "minLength": 1},
            "on_error": {"type": ["string", "null"]},
        },
        "additionalProperties": False,
    }

    collect_input_schema: dict[str, Any] = {
        "type": "object",
        "required": ["kind", "prompt", "fields", "next_step"],
        "properties": {
            "kind": {"const": StepKind.COLLECT_INPUT.value},
            "prompt": {"type": "string", "minLength": 1},
            "fields": {
                "type": "array",
                "minItems": 1,
                "items": field_spec_schema,
            },
            "next_step": {"type": "string", "minLength": 1},
        },
        "additionalProperties": False,
    }

    confirm_action_schema: dict[str, Any] = {
        "type": "object",
        "required": ["kind", "prompt", "on_confirmed"],
        "properties": {
            "kind": {"const": StepKind.CONFIRM_ACTION.value},
            "prompt": {"type": "string", "minLength": 1},
            "operation_key": {"type": ["string", "null"]},
            "summary_bindings": {"type": "object"},
            "on_confirmed": {"type": "string", "minLength": 1},
            "on_cancelled": {"type": ["string", "null"]},
        },
        "additionalProperties": False,
    }

    check_job_status_schema: dict[str, Any] = {
        "type": "object",
        "required": [
            "kind",
            "operation_key",
            "job_id_binding",
            "input_bindings",
            "status_pointer",
            "pending_statuses",
            "ready_statuses",
            "failed_statuses",
            "on_ready",
        ],
        "properties": {
            "kind": {"const": StepKind.CHECK_JOB_STATUS.value},
            "operation_key": {"type": "string", "minLength": 1},
            "job_id_binding": {"type": "string", "minLength": 1},
            "input_bindings": {"type": "object"},
            "status_pointer": {"type": "string"},
            "pending_statuses": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string", "minLength": 1},
            },
            "ready_statuses": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string", "minLength": 1},
            },
            "failed_statuses": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string", "minLength": 1},
            },
            "result_mappings": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            },
            "error_pointer": {"type": ["string", "null"]},
            "on_pending": {"type": ["string", "null"]},
            "on_ready": {"type": "string", "minLength": 1},
            "on_failed": {"type": ["string", "null"]},
        },
        "additionalProperties": False,
    }

    finish_schema: dict[str, Any] = {
        "type": "object",
        "required": ["kind"],
        "properties": {
            "kind": {"const": StepKind.FINISH.value},
            "outcome": {"type": "string", "enum": ["completed", "failed"]},
            "message": {"type": "string"},
            "result_bindings": {"type": "object"},
        },
        "additionalProperties": False,
    }

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Chatbotify Declarative Workflow",
        "type": "object",
        "required": ["format_version", "workflow_key", "start_step", "steps"],
        "properties": {
            "format_version": {"const": WORKFLOW_FORMAT_VERSION},
            "workflow_key": {"type": "string", "minLength": 1},
            "title": {"type": "string"},
            "description": {"type": "string"},
            "start_step": {"type": "string", "minLength": 1},
            "max_auto_transitions": {"type": "integer", "minimum": 1, "default": 8},
            "steps": {
                "type": "object",
                "minProperties": 1,
                "additionalProperties": {
                    "oneOf": [
                        call_operation_schema,
                        collect_input_schema,
                        confirm_action_schema,
                        check_job_status_schema,
                        finish_schema,
                    ]
                },
            },
        },
        "additionalProperties": False,
    }


if __name__ == "__main__":  # pragma: no cover
    sys.stdout.write(json.dumps(export_workflow_json_schema(), indent=2) + "\n")
