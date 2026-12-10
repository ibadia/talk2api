"""Unit tests for CLI entrypoints, edge-case validation, and error paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chatbot_core.importer import (
    ImportInput,
    SpecImportError,
    extract_swagger_ui_target,
    parse_openapi_spec,
    validate_operation_arguments,
)
from chatbot_core.importer.parser import _main as parser_main
from chatbot_core.workflow import (
    RunState,
    RunStatus,
    TransitionAction,
    parse_workflow_definition,
    replay_golden_trace,
    step_workflow,
    validate_binding_value,
)
from chatbot_core.workflow.pointer import BindingResolutionError, resolve_binding
from chatbot_core.workflow.reducer import _main as reducer_main

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "portable"


def test_parser_cli_and_edge_cases(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    spec_path = FIXTURES_DIR / "demo_analytics_openapi_31.json"
    assert parser_main(["parser"]) == 2
    assert parser_main(["parser", str(tmp_path / "missing.json")]) == 1

    bad_file = tmp_path / "bad.yaml"
    bad_file.write_text(
        "swagger: '2.0'\ninfo:\n  title: x\n  version: '1'\npaths: {}\n",
        encoding="utf-8",
    )
    assert parser_main(["parser", str(bad_file)]) == 1

    assert parser_main(["parser", str(spec_path)]) == 0
    captured = capsys.readouterr()
    assert '"openapi_version": "3.1.0"' in captured.out

    # Cover unsupported descriptor validation and schema combinators (allOf/anyOf/oneOf)
    parsed = parse_openapi_spec(
        ImportInput(content=spec_path.read_bytes(), source_type="json")
    )
    ops = {op.operation_key: op for op in parsed.operations}
    upload_errs = validate_operation_arguments(ops["POST /api/v1/uploads"], {})
    assert any("unsupported" in err for err in upload_errs)
    assert validate_operation_arguments(ops["GET /api/v1/campaigns"], "not-a-dict")

    combo_spec = {
        "openapi": "3.1.0",
        "info": {"title": "Combos", "version": "1.0"},
        "paths": {
            "/combo": {
                "post": {
                    "operationId": "combo",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/problem+json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "score": {
                                            "type": "number",
                                            "exclusiveMinimum": 0,
                                            "exclusiveMaximum": 10,
                                        },
                                        "flag": {"type": "boolean"},
                                        "choice": {
                                            "oneOf": [
                                                {"type": "string"},
                                                {"type": "integer"},
                                            ]
                                        },
                                        "either": {
                                            "anyOf": [
                                                {"type": "string"},
                                                {"type": "boolean"},
                                            ]
                                        },
                                        "both": {
                                            "allOf": [
                                                {"type": "string", "minLength": 2},
                                                {"type": "string", "maxLength": 5},
                                            ]
                                        },
                                    },
                                }
                            }
                        },
                    },
                }
            }
        },
    }
    combo_op = parse_openapi_spec(
        ImportInput(content=json.dumps(combo_spec), source_type="json")
    ).operations[0]
    assert (
        validate_operation_arguments(
            combo_op,
            {
                "body": {
                    "score": 5.5,
                    "flag": True,
                    "choice": "ok",
                    "either": False,
                    "both": "abc",
                }
            },
        )
        == []
    )
    combo_errs = validate_operation_arguments(
        combo_op,
        {
            "body": {
                "score": 0,
                "flag": "no",
                "choice": [],
                "either": 99,
                "both": "abcdef",
            }
        },
    )
    assert len(combo_errs) >= 5
    assert combo_op.to_json().startswith("{")

    with pytest.raises(SpecImportError, match="Unsupported import source_type"):
        parse_openapi_spec(ImportInput(content="{}", source_type="xml"))


def test_swagger_html_comments_escapes_and_js_object_fallback() -> None:
    html_bytes = b"""
    <html>
      <script>
        /* Multi-line
           block comment with { braces } and "quotes" */
        // Single-line comment
        SwaggerUIBundle({
          dom_id: '#swagger-ui',
          /* block comment inside config */
          spec: {
            // line comment inside spec
            /* block comment inside spec */
            openapi: '3.1.0',
            info: { title: 'JS \\'Unquoted\\' "API"', version: '1.0' },
            paths: {
              '/ok': { get: { operationId: 'ok' } },
            },
          },
        });
      </script>
    </html>
    """
    res = extract_swagger_ui_target(html_bytes)
    assert res.inline_spec is not None
    assert res.inline_spec["openapi"] == "3.1.0"


def test_pointer_validation_and_dollar_ref_branches() -> None:
    validate_binding_value({"a": ["state.x", {"$ref": "input.y"}]})
    assert resolve_binding({"$ref": "state.x"}, state={"x": 1}) == 1
    assert resolve_binding({"$ref": "input.y"}, state={}, input_data={"y": 2}) == 2

    with pytest.raises(BindingResolutionError):
        validate_binding_value({"$ref": 123})
    with pytest.raises(BindingResolutionError):
        validate_binding_value("literal", require_ref=True)
    with pytest.raises(BindingResolutionError):
        validate_binding_value(["state.x"], require_ref=True)
    with pytest.raises(BindingResolutionError):
        validate_binding_value({"a": 1}, require_ref=True)
    with pytest.raises(BindingResolutionError):
        validate_binding_value(123, require_ref=True)
    with pytest.raises(BindingResolutionError):
        resolve_binding({"$ref": "response:/a"}, state={}, last_response=None)
    with pytest.raises(BindingResolutionError):
        resolve_binding({"$ref": "response:/missing"}, state={}, last_response={"a": 1})


def test_reducer_collect_input_validation_and_cancel_branch() -> None:
    wf = parse_workflow_definition(
        {
            "format_version": "1.0",
            "workflow_key": "collect_and_cancel",
            "start_step": "collect",
            "steps": {
                "collect": {
                    "kind": "collect_input",
                    "prompt": "Provide inputs",
                    "fields": [
                        {"name": "count", "type": "integer", "required": True},
                        {"name": "ratio", "type": "number", "required": True},
                        {"name": "active", "type": "boolean", "required": True},
                        {
                            "name": "fmt",
                            "type": "string",
                            "required": True,
                            "enum": ["a", "b"],
                        },
                        {
                            "name": "rng",
                            "type": "object",
                            "required": True,
                            "required_properties": ["start"],
                            "properties": {"start": {"type": "string"}},
                        },
                        {
                            "name": "choices",
                            "type": "array",
                            "multiple": True,
                            "required": True,
                            "min_items": 1,
                            "options_from": "state.opts",
                        },
                    ],
                    "next_step": "confirm",
                },
                "confirm": {
                    "kind": "confirm_action",
                    "prompt": "Proceed?",
                    "on_confirmed": "done",
                    "on_cancelled": "cancelled_finish",
                },
                "done": {"kind": "finish", "outcome": "completed", "message": "Done"},
                "cancelled_finish": {
                    "kind": "finish",
                    "outcome": "completed",
                    "message": "Cancelled cleanly",
                },
            },
        }
    )

    state = RunState(
        current_step="collect",
        status=RunStatus.WAITING_INPUT,
        state={"opts": [{"id": "o1", "name": "Opt 1"}]},
    )
    bad = step_workflow(
        wf,
        state,
        user_input={
            "count": True,
            "ratio": "bad",
            "active": "bad",
            "fmt": "z",
            "rng": {"start": 123},
            "choices": [],
        },
    )
    assert bad.action == TransitionAction.WAIT_INPUT
    assert len(bad.next_state.pending_prompt["validation_errors"]) >= 6

    good = step_workflow(
        wf,
        state,
        user_input={
            "count": 3,
            "ratio": 1.5,
            "active": True,
            "fmt": "a",
            "rng": {"start": "2026-01-01"},
            "choices": ["Opt 1"],
        },
    )
    assert good.action == TransitionAction.WAIT_CONFIRMATION
    assert good.to_dict()["action"] == "wait_confirmation"

    cancelled = step_workflow(wf, good.next_state, confirmation_decision="cancel")
    assert cancelled.action == TransitionAction.FINISH
    assert cancelled.next_state.current_step == "cancelled_finish"
    assert cancelled.next_state.status == RunStatus.COMPLETED


def test_reducer_cli_and_trace_mismatch_reporting(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    wf_path = FIXTURES_DIR / "demo_report_workflow_v1.json"
    trace_path = FIXTURES_DIR / "demo_workflow_golden_trace.json"

    assert reducer_main(["reducer"]) == 2
    assert reducer_main(["reducer", str(tmp_path / "no.json"), str(trace_path)]) == 1
    assert reducer_main(["reducer", str(wf_path), str(tmp_path / "no.json")]) == 1

    assert reducer_main(["reducer", str(wf_path), str(trace_path)]) == 0
    captured = capsys.readouterr()
    assert '"final_status": "completed"' in captured.out

    # Verify trace mismatch triggers failure
    bad_trace = json.loads(trace_path.read_text(encoding="utf-8"))
    bad_trace["steps"][0]["expected"]["action"] = "finish"
    bad_trace_file = tmp_path / "bad_trace.json"
    bad_trace_file.write_text(json.dumps(bad_trace), encoding="utf-8")
    assert reducer_main(["reducer", str(wf_path), str(bad_trace_file)]) == 1

    wf_def = parse_workflow_definition(json.loads(wf_path.read_text(encoding="utf-8")))
    with pytest.raises(AssertionError, match="action mismatch"):
        replay_golden_trace(wf_def, bad_trace)
