from __future__ import annotations

import json

import httpx
import pytest
from rest_framework.test import APIClient

from apps.conversations.models import WorkflowRun, WorkflowRunStatus
from apps.conversations.tests.helpers import (
    public_resolver,
    setup_demo_workspace,
)
from apps.integrations.models import ConfirmationStatus, OperationConfirmation


@pytest.mark.django_db
def test_full_six_step_demo_report_workflow_end_to_end_via_chat_api(monkeypatch):
    setup = setup_demo_workspace("dc-e2e", require_confirm_on_create=True)
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]

    upstream_log: list[tuple[str, str]] = []
    status_poll_count = 0

    def _demo_api_handler(request: httpx.Request) -> httpx.Response:
        nonlocal status_poll_count
        upstream_log.append((request.method, request.url.path))
        assert request.headers.get("Authorization") == "Bearer dc-user-jwt"

        if request.method == "GET" and request.url.path == "/api/v1/campaigns":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "cmp_101", "name": "Spring Launch"},
                        {"id": "cmp_202", "name": "Summer Promo"},
                    ]
                },
            )
        if (
            request.method == "GET"
            and request.url.path == "/api/v1/campaigns/cmp_101/channels"
        ):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "ch_meta", "name": "Meta Ads"},
                        {"id": "ch_google", "name": "Google Search"},
                        {"id": "ch_tiktok", "name": "TikTok Ads"},
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            body = json.loads(request.content.decode("utf-8"))
            assert body == {
                "campaign_id": "cmp_101",
                "channel_ids": ["ch_meta", "ch_google"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            }
            assert request.headers.get("Idempotency-Key")
            return httpx.Response(
                202,
                json={"data": {"report_id": "rep_9001", "status": "queued"}},
            )
        if request.method == "GET" and request.url.path == "/api/v1/reports/rep_9001":
            status_poll_count += 1
            if status_poll_count == 1:
                return httpx.Response(
                    200,
                    json={"data": {"report_id": "rep_9001", "status": "running"}},
                )
            return httpx.Response(
                200,
                json={
                    "data": {
                        "report_id": "rep_9001",
                        "status": "completed",
                        "download_url": "https://api.acme-analytics.example/downloads/rep_9001.pdf",
                        "completed_at": "2026-12-09T18:05:00Z",
                    }
                },
            )
        return httpx.Response(404, json={"error": "unexpected path"})

    mock_client = httpx.Client(transport=httpx.MockTransport(_demo_api_handler))
    orig_exec = __import__(
        "apps.integrations.services.executor_service", fromlist=["execute_operation"]
    ).execute_operation

    def _patched_exec(context, **kwargs):
        kwargs["http_client"] = mock_client
        kwargs["resolver"] = public_resolver
        return orig_exec(context, **kwargs)

    monkeypatch.setattr(
        "apps.conversations.services.workflow_runner_service.execute_operation",
        _patched_exec,
    )

    client = APIClient()
    client.force_authenticate(user=user)
    auth_headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": "Bearer dc-user-jwt"}

    # Step 0: Create conversation
    conv_resp = client.post(
        "/api/v1/conversations/",
        {
            "workspace_id": ws.id,
            "assistant_id": assistant.id,
            "title": "Acme Analytics Flow",
        },
    )
    assert conv_resp.status_code == 201
    conv_id = conv_resp.data["data"]["id"]

    # Turn 1: Trigger report workflow via natural intent -> lists campaigns -> WAITING_INPUT
    t1 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "step-1",
            "message": "Please create a Acme Analytics report for my campaign",
        },
        **auth_headers,
    )
    assert t1.status_code == 200
    run_id = t1.data["data"]["workflow_run"]["id"]
    assert t1.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.WAITING_INPUT
    assert t1.data["data"]["workflow_run"]["current_step"] == "select_campaign"
    assert any(
        ev["type"] == "workflow.input_required"
        for ev in t1.data["data"]["turn"]["structured_events"]
    )

    # Turn 2: Select campaign by name -> lists channels -> WAITING_INPUT
    t2 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "step-2",
            "selection": {"campaign_id": "Spring Launch"},
        },
        **auth_headers,
    )
    assert t2.status_code == 200
    assert t2.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.WAITING_INPUT
    assert (
        t2.data["data"]["workflow_run"]["current_step"] == "select_channels_and_fields"
    )
    assert t2.data["data"]["workflow_run"]["typed_state"]["campaign_id"] == "cmp_101"

    # Turn 3: Select channels, date_range, format -> creates OperationConfirmation -> WAITING_CONFIRMATION
    t3 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "step-3",
            "selection": {
                "channel_ids": ["ch_meta", "Google Search"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            },
        },
        **auth_headers,
    )
    assert t3.status_code == 200
    run_data_3 = t3.data["data"]["workflow_run"]
    assert run_data_3["status"] == WorkflowRunStatus.WAITING_CONFIRMATION
    assert run_data_3["current_step"] == "confirm_report_submission"
    conf_id = run_data_3["pending_confirmation_id"]
    assert conf_id is not None
    conf_events = [
        ev
        for ev in t3.data["data"]["turn"]["structured_events"]
        if ev["type"] == "workflow.confirmation_required"
    ]
    assert len(conf_events) == 1
    assert conf_events[0]["confirmation_id"] == conf_id
    assert "POST /api/v1/reports" in conf_events[0]["target_summary"]

    # Turn 4: Confirm submission -> consumes confirmation -> submits report -> workflow.queued ENDS TURN
    t4 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "step-4",
            "confirmation_action": "confirm",
        },
        **auth_headers,
    )
    assert t4.status_code == 200
    run_data_4 = t4.data["data"]["workflow_run"]
    assert run_data_4["status"] == WorkflowRunStatus.QUEUED
    assert run_data_4["upstream_job_id"] == "rep_9001"
    assert run_data_4["next_check_after"] is not None
    assert any(
        ev["type"] == "workflow.queued"
        for ev in t4.data["data"]["turn"]["structured_events"]
    )
    # Never claims completed when queued
    assert "ready for download" not in t4.data["data"]["turn"]["assistant_text"].lower()
    assert (
        OperationConfirmation.objects.get(id=conf_id).status
        == ConfirmationStatus.CONSUMED
    )

    # Step 5: Reload conversation & workflow run state
    reload_resp = client.get(f"/api/v1/conversations/{conv_id}/")
    assert reload_resp.status_code == 200
    assert reload_resp.data["data"]["active_workflow_run"]["id"] == run_id
    assert reload_resp.data["data"]["active_workflow_run"]["status"] == "queued"

    run_detail = client.get(f"/api/v1/workflow-runs/{run_id}/")
    assert run_detail.status_code == 200
    assert run_detail.data["data"]["upstream_job_id"] == "rep_9001"

    # Step 6a: First status-check returns running -> stays QUEUED with updated backoff
    poll_1 = client.post(
        f"/api/v1/workflow-runs/{run_id}/status-check/",
        {"force": True},
        **auth_headers,
    )
    assert poll_1.status_code == 200
    assert poll_1.data["data"]["checked"] is True
    assert poll_1.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.QUEUED
    assert poll_1.data["data"]["workflow_run"]["check_attempts"] == 1

    # Step 6b: Second status-check returns completed -> terminal COMPLETED with download URL
    poll_2 = client.post(
        f"/api/v1/workflow-runs/{run_id}/status-check/",
        {"force": True},
        **auth_headers,
    )
    assert poll_2.status_code == 200
    assert poll_2.data["data"]["checked"] is True
    final_run = poll_2.data["data"]["workflow_run"]
    assert final_run["status"] == WorkflowRunStatus.COMPLETED
    assert final_run["result_data"] == {
        "campaign_id": "cmp_101",
        "channel_ids": ["ch_meta", "ch_google"],
        "completed_at": "2026-12-09T18:05:00Z",
        "download_url": "https://api.acme-analytics.example/downloads/rep_9001.pdf",
        "format": "pdf",
        "report_id": "rep_9001",
    }
    assert any(
        ev["type"] == "workflow.completed" for ev in poll_2.data["data"]["events"]
    )

    # Step 6c: Polling an already-terminal run does not call upstream again
    poll_3 = client.post(
        f"/api/v1/workflow-runs/{run_id}/status-check/",
        {"force": True},
        **auth_headers,
    )
    assert poll_3.status_code == 200
    assert poll_3.data["data"]["checked"] is False
    assert status_poll_count == 2
    assert upstream_log == [
        ("GET", "/api/v1/campaigns"),
        ("GET", "/api/v1/campaigns/cmp_101/channels"),
        ("POST", "/api/v1/reports"),
        ("GET", "/api/v1/reports/rep_9001"),
        ("GET", "/api/v1/reports/rep_9001"),
    ]
    mock_client.close()


@pytest.mark.django_db
def test_cancelling_workflow_confirmation_cancels_run_and_confirmation_record(
    monkeypatch,
):
    setup = setup_demo_workspace("dc-cancel", require_confirm_on_create=True)
    ws = setup["workspace"]
    user = setup["user"]

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(200, json={"data": [{"id": "cmp_1", "name": "C1"}]})
        if request.url.path == "/api/v1/campaigns/cmp_1/channels":
            return httpx.Response(200, json={"data": [{"id": "ch_1", "name": "Meta"}]})
        raise AssertionError("POST /api/v1/reports must never be called when cancelled")

    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    orig_exec = __import__(
        "apps.integrations.services.executor_service", fromlist=["execute_operation"]
    ).execute_operation

    def _patched_exec(context, **kwargs):
        kwargs["http_client"] = mock_client
        kwargs["resolver"] = public_resolver
        return orig_exec(context, **kwargs)

    monkeypatch.setattr(
        "apps.conversations.services.workflow_runner_service.execute_operation",
        _patched_exec,
    )

    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": "Bearer dc-cancel-tok"}

    conv_id = client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": setup["assistant"].id},
    ).data["data"]["id"]

    client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "c-1", "workflow_key": "demo_create_report_v1"},
        **headers,
    )
    client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "c-2", "selection": {"campaign_id": "cmp_1"}},
        **headers,
    )
    t3 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "c-3",
            "selection": {
                "channel_ids": ["ch_1"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "csv",
            },
        },
        **headers,
    )
    conf_id = t3.data["data"]["workflow_run"]["pending_confirmation_id"]

    t4 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "c-4", "confirmation_action": "cancel"},
        **headers,
    )
    assert t4.status_code == 200
    assert t4.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.CANCELLED
    assert (
        OperationConfirmation.objects.get(id=conf_id).status
        == ConfirmationStatus.CANCELLED
    )
    assert (
        WorkflowRun.objects.get(id=t4.data["data"]["workflow_run"]["id"]).is_terminal
        is True
    )
    mock_client.close()


@pytest.mark.django_db
def test_plain_text_workflow_replies_and_unknown_workflow_key_handling(monkeypatch):
    setup = setup_demo_workspace("dc-plaintext", require_confirm_on_create=False)
    ws = setup["workspace"]
    user = setup["user"]

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(
                200, json={"data": [{"id": "cmp_1", "name": "Spring"}]}
            )
        if request.url.path == "/api/v1/campaigns/cmp_1/channels":
            return httpx.Response(200, json={"data": [{"id": "ch_1", "name": "Meta"}]})
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            return httpx.Response(
                202, json={"data": {"report_id": "rep_pt", "status": "queued"}}
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    orig_exec = __import__(
        "apps.integrations.services.executor_service", fromlist=["execute_operation"]
    ).execute_operation

    def _patched_exec(context, **kwargs):
        kwargs["http_client"] = mock_client
        kwargs["resolver"] = public_resolver
        return orig_exec(context, **kwargs)

    monkeypatch.setattr(
        "apps.conversations.services.workflow_runner_service.execute_operation",
        _patched_exec,
    )

    client = APIClient()
    client.force_authenticate(user=user)
    headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": "Bearer dc-pt-tok"}

    conv_id = client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": setup["assistant"].id},
    ).data["data"]["id"]

    # Unknown workflow key returns 404 and records failed turn cleanly
    missing_wf = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "pt-0", "workflow_key": "nonexistent_workflow"},
        **headers,
    )
    assert missing_wf.status_code == 404
    assert missing_wf.data["error"]["code"] == "WORKFLOW_NOT_FOUND"

    # Start workflow, reply with plain text "Spring" for single-field campaign selection
    client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "pt-1", "workflow_key": "demo_create_report_v1"},
        **headers,
    )
    t2 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "pt-2", "message": "Spring"},
        **headers,
    )
    assert t2.status_code == 200
    assert (
        t2.data["data"]["workflow_run"]["current_step"] == "select_channels_and_fields"
    )

    # Select channels, then confirm using plain text "yes"
    client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "pt-3",
            "selection": {
                "channel_ids": ["ch_1"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            },
        },
        **headers,
    )
    t4 = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "pt-4", "message": "yes"},
        **headers,
    )
    assert t4.status_code == 200
    assert t4.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.QUEUED
    assert t4.data["data"]["workflow_run"]["upstream_job_id"] == "rep_pt"
    mock_client.close()
