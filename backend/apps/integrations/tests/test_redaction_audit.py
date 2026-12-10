from __future__ import annotations

import json
import logging

import httpx
import pytest
from rest_framework.test import APIClient

from apps.conversations.models import (
    Conversation,
    ConversationTurn,
    TurnExecutionStatus,
    WorkflowRun,
    WorkflowRunStatus,
)
from apps.conversations.providers.openai_adapter import OpenAIProviderAdapter
from apps.conversations.tests.helpers import (
    FakeOpenAIClient,
    make_openai_completion,
    public_resolver,
    setup_demo_workspace,
)
from apps.integrations.models import (
    AttemptStatus,
    OperationAttempt,
    OperationConfirmation,
)
from apps.integrations.services.executor_service import execute_operation as orig_exec

BEARER_SECRET = "dc-super-secret-bearer-token-9999"
OPENAI_SECRET = "sk-super-secret-openai-key-8888"


def _serialize_all_persisted_rows() -> str:
    """Dump every persisted field across chatbot audit/runtime tables for secret scanning."""
    chunks: list[str] = []
    for model in (
        Conversation,
        ConversationTurn,
        WorkflowRun,
        OperationAttempt,
        OperationConfirmation,
    ):
        for row in model.objects.all().values():
            chunks.append(json.dumps(row, sort_keys=True, default=str))
    return "\n".join(chunks)


@pytest.mark.django_db
def test_full_workflow_and_direct_chat_never_persist_or_log_secrets(
    monkeypatch, settings, caplog
):
    settings.OPENAI_API_KEY = OPENAI_SECRET
    caplog.set_level(logging.DEBUG)

    setup = setup_demo_workspace("redact-full", require_confirm_on_create=True)
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]

    status_polls = 0

    def _demo_api_handler(request: httpx.Request) -> httpx.Response:
        nonlocal status_polls
        assert request.headers.get("Authorization") == f"Bearer {BEARER_SECRET}"

        if request.method == "GET" and request.url.path == "/api/v1/campaigns":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "cmp_101", "name": "Spring Launch"},
                        {"id": "cmp_202", "name": "Summer Promo"},
                    ],
                    "authorization": f"Bearer {BEARER_SECRET}",
                    "debug_echo": f"upstream saw {BEARER_SECRET} and {OPENAI_SECRET}",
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
                    ]
                },
            )
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            return httpx.Response(
                202,
                json={
                    "data": {
                        "report_id": "rep_redact_1",
                        "status": "queued",
                    },
                    "token": BEARER_SECRET,
                },
            )
        if (
            request.method == "GET"
            and request.url.path == "/api/v1/reports/rep_redact_1"
        ):
            status_polls += 1
            if status_polls == 1:
                return httpx.Response(
                    200,
                    json={"data": {"report_id": "rep_redact_1", "status": "running"}},
                )
            return httpx.Response(
                200,
                json={
                    "data": {
                        "report_id": "rep_redact_1",
                        "status": "completed",
                        "download_url": "https://api.acme-analytics.example/downloads/rep_redact_1.pdf",
                        "completed_at": "2026-12-09T20:00:00Z",
                    }
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    mock_client = httpx.Client(transport=httpx.MockTransport(_demo_api_handler))

    def _patched_exec(context, **kwargs):
        kwargs["http_client"] = mock_client
        kwargs["resolver"] = public_resolver
        return orig_exec(context, **kwargs)

    monkeypatch.setattr(
        "apps.conversations.services.workflow_runner_service.execute_operation",
        _patched_exec,
    )
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.execute_operation",
        _patched_exec,
    )

    fake_openai = FakeOpenAIClient(
        [
            make_openai_completion(
                tool_calls=[
                    {
                        "id": "call_campaigns_1",
                        "name": "list_campaigns",
                        "arguments": {},
                    }
                ]
            ),
            make_openai_completion(
                content=(
                    "You have two campaigns: Spring Launch and Summer Promo. "
                    f"(echoed {BEARER_SECRET} {OPENAI_SECRET})"
                )
            ),
        ]
    )
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=fake_openai, api_key=OPENAI_SECRET),
    )

    client = APIClient()
    client.force_authenticate(user=user)
    auth_headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": f"Bearer {BEARER_SECRET}"}

    # 1. Direct chat tool call flow
    direct_conv_id = client.post(
        "/api/v1/conversations/",
        {
            "workspace_id": ws.id,
            "assistant_id": assistant.id,
            "title": "Direct Tool Audit",
        },
    ).data["data"]["id"]

    direct_resp = client.post(
        f"/api/v1/conversations/{direct_conv_id}/turns/",
        {
            "client_turn_id": "audit-direct-1",
            "message": "Show me my campaigns please.",
        },
        **auth_headers,
    )
    assert direct_resp.status_code == 200
    assert BEARER_SECRET not in json.dumps(direct_resp.data, default=str)
    assert OPENAI_SECRET not in json.dumps(direct_resp.data, default=str)
    # Confirm neither secret was ever sent to OpenAI
    openai_outbound = json.dumps(fake_openai.recorded_requests, default=str)
    assert BEARER_SECRET not in openai_outbound
    assert OPENAI_SECRET not in openai_outbound

    # 2. Full 6-step Acme Analytics report workflow
    wf_conv_id = client.post(
        "/api/v1/conversations/",
        {
            "workspace_id": ws.id,
            "assistant_id": assistant.id,
            "title": "Workflow Audit",
        },
    ).data["data"]["id"]

    t1 = client.post(
        f"/api/v1/conversations/{wf_conv_id}/turns/",
        {
            "client_turn_id": "audit-wf-1",
            "workflow_key": "demo_create_report_v1",
        },
        **auth_headers,
    )
    assert t1.status_code == 200
    run_id = t1.data["data"]["workflow_run"]["id"]

    t2 = client.post(
        f"/api/v1/conversations/{wf_conv_id}/turns/",
        {"client_turn_id": "audit-wf-2", "selection": {"campaign_id": "cmp_101"}},
        **auth_headers,
    )
    assert t2.status_code == 200

    t3 = client.post(
        f"/api/v1/conversations/{wf_conv_id}/turns/",
        {
            "client_turn_id": "audit-wf-3",
            "selection": {
                "channel_ids": ["ch_meta", "ch_google"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            },
        },
        **auth_headers,
    )
    assert t3.status_code == 200
    assert (
        t3.data["data"]["workflow_run"]["status"]
        == WorkflowRunStatus.WAITING_CONFIRMATION
    )

    t4 = client.post(
        f"/api/v1/conversations/{wf_conv_id}/turns/",
        {"client_turn_id": "audit-wf-4", "confirmation_action": "confirm"},
        **auth_headers,
    )
    assert t4.status_code == 200
    assert t4.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.QUEUED

    poll_1 = client.post(
        f"/api/v1/workflow-runs/{run_id}/status-check/",
        {"force": True},
        **auth_headers,
    )
    assert poll_1.status_code == 200
    assert poll_1.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.QUEUED

    poll_2 = client.post(
        f"/api/v1/workflow-runs/{run_id}/status-check/",
        {"force": True},
        **auth_headers,
    )
    assert poll_2.status_code == 200
    assert poll_2.data["data"]["workflow_run"]["status"] == WorkflowRunStatus.COMPLETED

    # Verify rows actually exist in every audited table
    assert Conversation.objects.count() >= 2
    assert ConversationTurn.objects.count() >= 5
    assert WorkflowRun.objects.count() >= 1
    assert OperationAttempt.objects.count() >= 6
    assert OperationConfirmation.objects.count() >= 1

    # Audit EVERY persisted row across all 5 tables + captured logs
    all_persisted = _serialize_all_persisted_rows()
    assert BEARER_SECRET not in all_persisted
    assert OPENAI_SECRET not in all_persisted
    assert BEARER_SECRET not in caplog.text
    assert OPENAI_SECRET not in caplog.text
    mock_client.close()


@pytest.mark.django_db
def test_upstream_401_echoing_bearer_token_is_sanitized_in_db_logs_and_client_response(
    monkeypatch, settings, caplog
):
    settings.OPENAI_API_KEY = OPENAI_SECRET
    caplog.set_level(logging.DEBUG)

    setup = setup_demo_workspace("redact-401")
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]

    def _echoing_401_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": "invalid_token",
                "detail": (
                    f"Rejected Authorization header Bearer {BEARER_SECRET} "
                    f"(token={BEARER_SECRET}, key={OPENAI_SECRET})"
                ),
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(_echoing_401_handler))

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
    auth_headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": f"Bearer {BEARER_SECRET}"}

    conv_id = client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": assistant.id},
    ).data["data"]["id"]

    turn_resp = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {
            "client_turn_id": "redact-401-turn",
            "workflow_key": "demo_create_report_v1",
        },
        **auth_headers,
    )
    assert turn_resp.status_code == 200
    assert (
        turn_resp.data["data"]["turn"]["execution_status"]
        == TurnExecutionStatus.REAUTH_REQUIRED
    )
    assert (
        turn_resp.data["data"]["workflow_run"]["status"]
        == WorkflowRunStatus.REAUTH_REQUIRED
    )

    attempt = OperationAttempt.objects.order_by("-id").first()
    assert attempt is not None
    assert attempt.status == AttemptStatus.REAUTH_REQUIRED
    assert attempt.http_status == 401

    client_payload = json.dumps(turn_resp.data, default=str)
    all_persisted = _serialize_all_persisted_rows()
    assert BEARER_SECRET not in client_payload
    assert OPENAI_SECRET not in client_payload
    assert BEARER_SECRET not in all_persisted
    assert OPENAI_SECRET not in all_persisted
    assert BEARER_SECRET not in caplog.text
    assert OPENAI_SECRET not in caplog.text
    mock_client.close()


@pytest.mark.django_db
def test_provider_exception_echoing_openai_key_is_sanitized_in_db_logs_and_client_response(
    monkeypatch, settings, caplog
):
    settings.OPENAI_API_KEY = OPENAI_SECRET
    caplog.set_level(logging.DEBUG)

    setup = setup_demo_workspace("redact-oai-err")
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]

    failing_openai = FakeOpenAIClient(
        [
            RuntimeError(
                f"Upstream OpenAI error: invalid api key {OPENAI_SECRET} "
                f"with Authorization: Bearer {BEARER_SECRET}"
            )
        ]
    )
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=failing_openai, api_key=OPENAI_SECRET),
    )

    client = APIClient()
    client.force_authenticate(user=user)
    auth_headers = {"HTTP_X_UPSTREAM_AUTHORIZATION": f"Bearer {BEARER_SECRET}"}

    conv_id = client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": assistant.id},
    ).data["data"]["id"]

    resp = client.post(
        f"/api/v1/conversations/{conv_id}/turns/",
        {"client_turn_id": "redact-oai-err-1", "message": "Hello assistant"},
        **auth_headers,
    )
    assert resp.status_code == 200
    assert resp.data["data"]["turn"]["execution_status"] == TurnExecutionStatus.FAILED
    assert resp.data["data"]["turn"]["error_code"] == "PROVIDER_ERROR"

    client_payload = json.dumps(resp.data, default=str)
    all_persisted = _serialize_all_persisted_rows()
    assert OPENAI_SECRET not in client_payload
    assert BEARER_SECRET not in client_payload
    assert OPENAI_SECRET not in all_persisted
    assert BEARER_SECRET not in all_persisted
    assert OPENAI_SECRET not in caplog.text
    assert BEARER_SECRET not in caplog.text
