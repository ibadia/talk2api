from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.conversations.models import (
    Conversation,
    ConversationTurn,
    TurnExecutionStatus,
    WorkflowRun,
    WorkflowRunStatus,
)
from apps.conversations.tests.helpers import setup_demo_workspace
from apps.integrations.models import ApiIntegration
from apps.users.factories import UserFactory


def _create_turns(conversation: Conversation, owner, count: int) -> None:
    existing = ConversationTurn.objects.filter(conversation=conversation).count()
    turns = [
        ConversationTurn(
            conversation=conversation,
            owner=owner,
            client_turn_id=f"turn-{existing + idx + 1}",
            sequence_number=existing + idx + 1,
            user_input={"message": f"User message {existing + idx + 1}"},
            assistant_text=f"Assistant reply {existing + idx + 1}",
            structured_events=[
                {
                    "type": "message.delta",
                    "content": f"Assistant reply {existing + idx + 1}",
                },
                {
                    "type": "turn.completed",
                    "client_turn_id": f"turn-{existing + idx + 1}",
                    "execution_status": TurnExecutionStatus.COMPLETED,
                },
            ],
            execution_status=TurnExecutionStatus.COMPLETED,
        )
        for idx in range(count)
    ]
    ConversationTurn.objects.bulk_create(turns)


@pytest.mark.django_db
def test_conversation_detail_query_count_is_constant_for_2_vs_15_turns():
    setup = setup_demo_workspace("qcount-conv")
    ws = setup["workspace"]
    user = setup["user"]
    conversation = Conversation.objects.create(
        workspace=ws,
        owner=user,
        assistant=setup["assistant"],
        assistant_revision=setup["assistant_revision"],
        title="Query Count Conversation",
    )
    WorkflowRun.objects.create(
        workspace=ws,
        owner=user,
        conversation=conversation,
        workflow_revision=setup["workflow_revision"],
        current_step="select_campaign",
        status=WorkflowRunStatus.WAITING_INPUT,
        typed_state={"campaigns": [{"id": "cmp_1", "name": "Spring"}]},
    )

    client = APIClient()
    client.force_authenticate(user=user)

    _create_turns(conversation, user, 2)
    with CaptureQueriesContext(connection) as ctx_small:
        resp_small = client.get(f"/api/v1/conversations/{conversation.id}/")
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]["turns"]) == 2

    _create_turns(conversation, user, 13)
    with CaptureQueriesContext(connection) as ctx_large:
        resp_large = client.get(f"/api/v1/conversations/{conversation.id}/")
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]["turns"]) == 15

    assert len(ctx_small) == len(ctx_large)
    assert len(ctx_large) <= 6


@pytest.mark.django_db
def test_workflow_run_detail_query_count_is_bounded_and_constant():
    setup = setup_demo_workspace("qcount-run")
    ws = setup["workspace"]
    user = setup["user"]
    conversation = Conversation.objects.create(
        workspace=ws,
        owner=user,
        assistant=setup["assistant"],
        assistant_revision=setup["assistant_revision"],
        title="Query Count Workflow",
    )
    run_one = WorkflowRun.objects.create(
        workspace=ws,
        owner=user,
        conversation=conversation,
        workflow_revision=setup["workflow_revision"],
        current_step="select_campaign",
        status=WorkflowRunStatus.WAITING_INPUT,
    )
    run_two = WorkflowRun.objects.create(
        workspace=ws,
        owner=user,
        conversation=conversation,
        workflow_revision=setup["workflow_revision"],
        current_step="poll_report_status",
        status=WorkflowRunStatus.QUEUED,
        upstream_job_id="rep_qcount_2",
        typed_state={
            "campaign_id": "cmp_1",
            "channel_ids": ["ch_1", "ch_2"],
            "format": "pdf",
        },
    )

    client = APIClient()
    client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx_one:
        resp_one = client.get(f"/api/v1/workflow-runs/{run_one.id}/")
    assert resp_one.status_code == 200

    with CaptureQueriesContext(connection) as ctx_two:
        resp_two = client.get(f"/api/v1/workflow-runs/{run_two.id}/")
    assert resp_two.status_code == 200

    assert len(ctx_one) == len(ctx_two)
    assert len(ctx_two) <= 5


@pytest.mark.django_db
def test_integrations_list_query_count_is_constant_for_2_vs_15_integrations():
    setup = setup_demo_workspace("qcount-int")
    ws = setup["workspace"]
    user = setup["user"]

    # setup already created 1 integration; add 1 more for a total of 2
    ApiIntegration.objects.create(
        workspace=ws,
        display_name="Integration 2",
        upstream_origin="https://api-2.acme-analytics.example",
    )

    client = APIClient()
    client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx_small:
        resp_small = client.get("/api/v1/integrations/?limit=20")
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]) == 2

    ApiIntegration.objects.bulk_create(
        [
            ApiIntegration(
                workspace=ws,
                display_name=f"Integration {idx}",
                upstream_origin=f"https://api-{idx}.acme-analytics.example",
            )
            for idx in range(3, 16)
        ]
    )

    with CaptureQueriesContext(connection) as ctx_large:
        resp_large = client.get("/api/v1/integrations/?limit=20")
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == 15

    assert len(ctx_small) == len(ctx_large)
    assert len(ctx_large) <= 6


@pytest.mark.django_db
def test_swagger_openapi_schema_renders_all_chatbot_v1_and_openai_paths():
    admin_user = UserFactory.create(
        email="openapi-audit-admin@example.com",
        is_staff=True,
        is_superuser=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin_user)

    response = client.get("/docs/?format=openapi")
    assert response.status_code == 200

    schema = response.json()
    paths = schema.get("paths", {})
    expected_paths = (
        "/api/v1/conversations/",
        "/api/v1/conversations/{conversation_id}/",
        "/api/v1/conversations/{conversation_id}/turns/",
        "/api/v1/workflow-runs/{run_id}/",
        "/api/v1/workflow-runs/{run_id}/status-check/",
        "/api/v1/integrations/",
        "/api/v1/integrations/{integration_id}/import-spec/",
        "/api/v1/integrations/{integration_id}/operations/",
        "/api/v1/integrations/assistants/{assistant_id}/publish/",
        "/api/v1/integrations/confirmations/",
        "/v1/chat/completions",
    )
    for expected in expected_paths:
        assert expected in paths, f"Missing OpenAPI path: {expected}"
