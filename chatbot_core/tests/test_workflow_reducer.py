"""Unit tests for the pure deterministic workflow state-machine reducer."""

from __future__ import annotations

import json
from pathlib import Path

from chatbot_core.workflow import (
    RunState,
    RunStatus,
    TransitionAction,
    parse_workflow_definition,
    replay_golden_trace,
    step_workflow,
)

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "portable"


def _load_demo_definition():
    wf_path = FIXTURES_DIR / "demo_report_workflow_v1.json"
    return parse_workflow_definition(json.loads(wf_path.read_text(encoding="utf-8")))


def test_full_demo_golden_trace_replay() -> None:
    definition = _load_demo_definition()
    trace_path = FIXTURES_DIR / "demo_workflow_golden_trace.json"
    trace = json.loads(trace_path.read_text(encoding="utf-8"))

    decisions = replay_golden_trace(definition, trace)
    assert len(decisions) == 10
    final_decision = decisions[-1]
    assert final_decision.action == TransitionAction.FINISH
    assert final_decision.next_state.status == RunStatus.COMPLETED
    assert final_decision.next_state.result["report_id"] == "rep_9001"
    assert final_decision.next_state.result["download_url"].endswith("rep_9001.pdf")


def test_invalid_and_ambiguous_selection_stays_in_waiting_input() -> None:
    definition = _load_demo_definition()
    ambiguous_state = RunState(
        current_step="select_campaign",
        status=RunStatus.WAITING_INPUT,
        state={
            "campaigns": [
                {"id": "cmp_1", "name": "Holiday"},
                {"id": "cmp_2", "name": "Holiday"},
            ]
        },
    )

    ambiguous_res = step_workflow(
        definition, ambiguous_state, user_input={"campaign_id": "Holiday"}
    )
    assert ambiguous_res.action == TransitionAction.WAIT_INPUT
    assert ambiguous_res.next_state.status == RunStatus.WAITING_INPUT
    assert ambiguous_res.next_state.current_step == "select_campaign"
    assert ambiguous_res.end_turn is True
    assert any(
        "Ambiguous selection" in err
        for err in ambiguous_res.next_state.pending_prompt["validation_errors"]
    )

    invalid_res = step_workflow(
        definition, ambiguous_state, user_input={"campaign_id": "cmp_999"}
    )
    assert invalid_res.next_state.status == RunStatus.WAITING_INPUT
    assert any(
        "Invalid selection" in err
        for err in invalid_res.next_state.pending_prompt["validation_errors"]
    )

    valid_res = step_workflow(
        definition, ambiguous_state, user_input={"campaign_id": "cmp_2"}
    )
    assert valid_res.action == TransitionAction.CALL_OPERATION
    assert valid_res.next_state.current_step == "list_channels"
    assert valid_res.mapped_arguments == {"path": {"campaign_id": "cmp_2"}}


def test_confirmation_approve_cancel_and_invalid_decision() -> None:
    definition = _load_demo_definition()
    confirm_state = RunState(
        current_step="confirm_report_submission",
        status=RunStatus.WAITING_CONFIRMATION,
        state={
            "campaign_id": "cmp_1",
            "channel_ids": ["ch_1"],
            "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
            "format": "csv",
        },
    )

    invalid = step_workflow(definition, confirm_state, confirmation_decision="maybe")
    assert invalid.action == TransitionAction.WAIT_CONFIRMATION
    assert invalid.next_state.status == RunStatus.WAITING_CONFIRMATION
    assert "validation_errors" in invalid.next_state.pending_confirmation

    cancelled = step_workflow(definition, confirm_state, confirmation_decision="cancel")
    assert cancelled.action == TransitionAction.FINISH
    assert cancelled.next_state.status == RunStatus.CANCELLED
    assert cancelled.end_turn is True
    assert cancelled.events[-1]["type"] == "workflow.cancelled"

    approved = step_workflow(definition, confirm_state, confirmation_decision="confirm")
    assert approved.action == TransitionAction.CALL_OPERATION
    assert approved.next_state.current_step == "submit_report"
    assert approved.operation_key == "POST /api/v1/reports"


def test_check_job_status_pending_ready_failed_and_unknown() -> None:
    definition = _load_demo_definition()
    polling_state = RunState(
        current_step="check_report_status",
        status=RunStatus.QUEUED,
        job_id="rep_42",
        state={
            "campaign_id": "cmp_1",
            "channel_ids": ["ch_1"],
            "format": "pdf",
            "report_id": "rep_42",
        },
    )

    pending = step_workflow(
        definition,
        polling_state,
        operation_result={"ok": True, "body": {"data": {"status": "queued"}}},
    )
    assert pending.action == TransitionAction.WAIT_QUEUED
    assert pending.next_state.status == RunStatus.QUEUED
    assert pending.end_turn is True
    assert pending.events[-1]["type"] == "workflow.queued"

    failed = step_workflow(
        definition,
        polling_state,
        operation_result={
            "ok": True,
            "body": {
                "data": {"status": "failed", "error_message": "Warehouse timeout"}
            },
        },
    )
    assert failed.action == TransitionAction.FAIL
    assert failed.next_state.status == RunStatus.FAILED
    assert failed.next_state.current_step == "finish_failed"
    assert failed.next_state.result == {
        "job_error": "Warehouse timeout",
        "report_id": "rep_42",
    }

    unknown = step_workflow(
        definition,
        polling_state,
        operation_result={"ok": True, "body": {"data": {"status": "mystery"}}},
    )
    assert unknown.action == TransitionAction.FAIL
    assert unknown.next_state.error["code"] == "unknown_job_status"


def test_max_auto_transitions_cap_and_operation_error_handling() -> None:
    cyclic_wf = parse_workflow_definition(
        {
            "format_version": "1.0",
            "workflow_key": "cyclic_cap_test",
            "start_step": "op_a",
            "max_auto_transitions": 2,
            "steps": {
                "op_a": {
                    "kind": "call_operation",
                    "operation_key": "GET /a",
                    "next_step": "op_b",
                    "on_error": "done",
                },
                "op_b": {
                    "kind": "call_operation",
                    "operation_key": "GET /b",
                    "next_step": "op_a",
                },
                "done": {
                    "kind": "finish",
                    "outcome": "failed",
                    "message": "Handled error",
                    "result_bindings": {"err": "state.last_error"},
                },
            },
        }
    )

    state = RunState(current_step="op_a", status=RunStatus.RUNNING)
    d1 = step_workflow(
        cyclic_wf,
        state,
        operation_result={"ok": True, "body": {}},
        auto_transitions_used=0,
    )
    assert d1.action == TransitionAction.CALL_OPERATION
    assert d1.next_state.current_step == "op_b"
    assert d1.auto_transitions_used == 1

    d2 = step_workflow(
        cyclic_wf,
        d1.next_state,
        operation_result={"ok": True, "body": {}},
        auto_transitions_used=d1.auto_transitions_used,
    )
    assert d2.action == TransitionAction.FAIL
    assert d2.next_state.status == RunStatus.FAILED
    assert d2.next_state.error["code"] == "max_auto_transitions_exceeded"
    assert d2.end_turn is True

    # Verify on_error routing and terminal state idempotency
    err_decision = step_workflow(
        cyclic_wf,
        RunState(current_step="op_a", status=RunStatus.RUNNING),
        operation_result={"ok": False, "error": "Upstream 502"},
    )
    assert err_decision.next_state.status == RunStatus.FAILED
    assert err_decision.next_state.result == {"err": "Upstream 502"}

    idem = step_workflow(cyclic_wf, err_decision.next_state)
    assert idem.next_state == err_decision.next_state
    assert idem.end_turn is True
