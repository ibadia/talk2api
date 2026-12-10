from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from chatbot_core.workflow.schema import export_workflow_json_schema
from chatbot_core.workflow.types import WORKFLOW_FORMAT_VERSION, StepKind


def test_exported_workflow_schema_is_valid_draft_2020_12():
    schema = export_workflow_json_schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema["properties"]["format_version"]["const"] == WORKFLOW_FORMAT_VERSION
    step_kinds = {
        variant["properties"]["kind"]["const"]
        for variant in schema["properties"]["steps"]["additionalProperties"]["oneOf"]
    }
    assert step_kinds == {kind.value for kind in StepKind}


def test_demo_report_workflow_fixture_matches_exported_json_schema():
    fixture_path = (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "portable"
        / "demo_report_workflow_v1.json"
    )
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=payload, schema=export_workflow_json_schema())


def test_workflow_json_schema_rejects_unknown_step_kind():
    schema = export_workflow_json_schema()
    invalid = {
        "format_version": WORKFLOW_FORMAT_VERSION,
        "workflow_key": "bad_wf",
        "start_step": "s1",
        "steps": {"s1": {"kind": "eval_script", "code": "1+1"}},
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=invalid, schema=schema)


def test_workflow_json_schema_rejects_invalid_version_or_non_positive_transitions():
    schema = export_workflow_json_schema()
    invalid = {
        "format_version": "2.0",
        "workflow_key": "bad_ver",
        "start_step": "done",
        "max_auto_transitions": 0,
        "steps": {"done": {"kind": "finish"}},
    }
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=invalid, schema=schema)
