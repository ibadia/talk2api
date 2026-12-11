"""Unit tests for static workflow definition validation."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from chatbot_core.importer import ImportInput, parse_openapi_spec
from chatbot_core.workflow import (
    WorkflowParseError,
    parse_workflow_definition,
    validate_workflow_definition,
)

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "portable"


def _load_demo_workflow_and_ops() -> tuple[dict, dict]:
    spec_path = FIXTURES_DIR / "demo_analytics_openapi_31.json"
    wf_path = FIXTURES_DIR / "demo_report_workflow_v1.json"
    parse_res = parse_openapi_spec(
        ImportInput(content=spec_path.read_bytes(), source_type="json")
    )
    granted = {op.operation_key: op for op in parse_res.operations}
    raw_wf = json.loads(wf_path.read_text(encoding="utf-8"))
    return raw_wf, granted


def test_valid_demo_workflow_passes_with_granted_operations() -> None:
    raw_wf, granted = _load_demo_workflow_and_ops()
    definition = parse_workflow_definition(raw_wf)
    report = validate_workflow_definition(definition, granted_operations=granted)
    assert report.valid is True
    assert report.errors == []
    assert report.to_dict() == {"errors": [], "valid": True}


def test_rejects_missing_targets_unreachable_steps_and_no_finish() -> None:
    raw_wf = {
        "format_version": "2.0",
        "workflow_key": "",
        "start_step": "step_a",
        "max_auto_transitions": 0,
        "steps": {
            "step_a": {
                "kind": "call_operation",
                "operation_key": "GET /a",
                "next_step": "step_a",
            },
            "orphan": {
                "kind": "finish",
                "outcome": "completed",
            },
            "dangling": {
                "kind": "collect_input",
                "prompt": "Pick one",
                "fields": [{"name": "x", "type": "string"}],
                "next_step": "does_not_exist",
            },
        },
    }

    report = validate_workflow_definition(parse_workflow_definition(raw_wf))
    assert report.valid is False
    codes = {err.code for err in report.errors}
    assert "invalid_format_version" in codes
    assert "missing_workflow_key" in codes
    assert "invalid_max_auto_transitions" in codes
    assert "missing_transition_target" in codes
    assert "unreachable_step" in codes
    assert "no_terminal_finish" in codes


def test_rejects_ungranted_unsupported_and_missing_required_bindings() -> None:
    raw_wf, granted = _load_demo_workflow_and_ops()
    broken = copy.deepcopy(raw_wf)
    # 1. Replace submit_report with unsupported upload op
    broken["steps"]["submit_report"]["operation_key"] = "POST /api/v1/uploads"
    # 2. Drop required path param in list_channels
    broken["steps"]["list_channels"]["input_bindings"] = {"path": {}, "bogus": {}}
    # 3. Point confirm_report_submission to ungranted op
    broken["steps"]["confirm_report_submission"][
        "operation_key"
    ] = "POST /api/v1/not-granted"

    report = validate_workflow_definition(
        parse_workflow_definition(broken), granted_operations=granted
    )
    assert report.valid is False
    codes = {err.code for err in report.errors}
    assert "operation_unsupported" in codes
    assert "operation_not_granted" in codes
    assert "missing_required_input_field" in codes
    assert "unknown_input_group" in codes


def test_rejects_overlapping_or_empty_status_enums() -> None:
    raw_wf, granted = _load_demo_workflow_and_ops()
    broken = copy.deepcopy(raw_wf)
    broken["steps"]["check_report_status"]["pending_statuses"] = ["queued", "completed"]
    broken["steps"]["check_report_status"]["failed_statuses"] = []

    report = validate_workflow_definition(
        parse_workflow_definition(broken), granted_operations=granted
    )
    assert report.valid is False
    codes = {err.code for err in report.errors}
    assert "overlapping_status_enums" in codes
    assert "invalid_status_enum_list" in codes


def test_rejects_invalid_bindings_pointers_and_malformed_definitions() -> None:
    raw_wf, _granted = _load_demo_workflow_and_ops()
    broken = copy.deepcopy(raw_wf)
    broken["steps"]["list_campaigns"]["input_bindings"] = {
        "query": {"status": "env.SECRET"}
    }
    broken["steps"]["list_campaigns"]["output_mappings"] = {
        "campaigns": "not_a_pointer"
    }
    broken["steps"]["select_campaign"]["fields"].append(
        {"name": "campaign_id", "type": "bogus", "options_from": "input.wrong_prefix"}
    )
    broken["steps"]["check_report_status"]["status_pointer"] = "/bad~2pointer"

    report = validate_workflow_definition(parse_workflow_definition(broken))
    assert report.valid is False
    codes = {err.code for err in report.errors}
    assert "invalid_binding" in codes
    assert "invalid_json_pointer" in codes
    assert "duplicate_field_name" in codes
    assert "invalid_field_type" in codes

    with pytest.raises(WorkflowParseError, match="unknown kind"):
        parse_workflow_definition(
            {
                "format_version": "1.0",
                "workflow_key": "bad",
                "start_step": "s1",
                "steps": {"s1": {"kind": "eval_python"}},
            }
        )
