from __future__ import annotations

import httpx
import pytest
from rest_framework.test import APIClient

from apps.conversations.models import Conversation, WorkflowRun
from apps.conversations.providers.openai_adapter import OpenAIProviderAdapter
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.services.workflow_runner_service import (
    start_or_resume_workflow_run,
)
from apps.conversations.tests.helpers import (
    FakeOpenAIClient,
    collect_async_stream,
    make_openai_completion,
    public_resolver,
    setup_demo_workspace,
)
from apps.integrations.models import Assistant
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership


@pytest.mark.django_db
def test_create_and_get_conversation_enforces_auth_and_published_assistant():
    setup = setup_demo_workspace("conv-crud")
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]

    # Unauthenticated request denied
    anon_client = APIClient()
    anon_resp = anon_client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": assistant.id},
    )
    assert anon_resp.status_code == 401

    client = APIClient()
    client.force_authenticate(user=user)

    # Unpublished assistant rejected
    unpublished = Assistant.objects.create(workspace=ws, name="Draft Bot")
    draft_resp = client.post(
        "/api/v1/conversations/",
        {"workspace_id": ws.id, "assistant_id": unpublished.id},
    )
    assert draft_resp.status_code == 400
    assert draft_resp.data["error"]["code"] == "ASSISTANT_NOT_PUBLISHED"

    # Valid creation pins active_revision
    create_resp = client.post(
        "/api/v1/conversations/",
        {
            "workspace_id": ws.id,
            "assistant_id": assistant.id,
            "title": "Q4 Campaign Chat",
        },
    )
    assert create_resp.status_code == 201
    conv_data = create_resp.data["data"]
    assert conv_data["workspace_id"] == ws.id
    assert conv_data["owner_id"] == user.id
    assert conv_data["assistant_revision_id"] == setup["assistant_revision"].id
    assert conv_data["title"] == "Q4 Campaign Chat"

    # Retrieve returns reload structure
    get_resp = client.get(f"/api/v1/conversations/{conv_data['id']}/")
    assert get_resp.status_code == 200
    assert get_resp.data["data"]["conversation"]["id"] == conv_data["id"]
    assert get_resp.data["data"]["turns"] == []
    assert get_resp.data["data"]["active_workflow_run"] is None


@pytest.mark.django_db
def test_two_workspace_and_cross_user_isolation_blocks_unauthorized_access():
    setup_a = setup_demo_workspace("iso-a")
    ws_a = setup_a["workspace"]
    owner_a = setup_a["user"]
    assistant_a = setup_a["assistant"]

    # Second user in SAME workspace (cross-user isolation)
    peer_a = UserFactory.create(email="peer-a@example.com")
    ensure_workspace_membership(peer_a, ws_a, role=WorkspaceRole.MEMBER)

    # User in DIFFERENT workspace (two-workspace isolation)
    ws_b = Organization.objects.create(name="Workspace B")
    user_b = UserFactory.create(email="user-b@example.com")
    ensure_workspace_membership(user_b, ws_b, role=WorkspaceRole.ADMIN)

    conv_a = create_conversation(
        workspace=ws_a,
        owner=owner_a,
        assistant=assistant_a,
        title="Private Thread",
    )
    run_a = WorkflowRun.objects.create(
        workspace=ws_a,
        owner=owner_a,
        conversation=conv_a,
        workflow_revision=setup_a["workflow_revision"],
        current_step="select_campaign",
        status="waiting_input",
    )

    # Workspace B user cannot create conversation with Workspace A assistant or workspace
    client_b = APIClient()
    client_b.force_authenticate(user=user_b)
    assert (
        client_b.post(
            "/api/v1/conversations/",
            {"workspace_id": ws_a.id, "assistant_id": assistant_a.id},
        ).status_code
        == 403
    )
    assert (
        client_b.post(
            "/api/v1/conversations/",
            {"workspace_id": ws_b.id, "assistant_id": assistant_a.id},
        ).status_code
        == 403
    )
    assert client_b.get(f"/api/v1/conversations/{conv_a.id}/").status_code == 404
    assert (
        client_b.post(
            f"/api/v1/conversations/{conv_a.id}/turns/",
            {"client_turn_id": "t-b", "message": "peek"},
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/workflow-runs/{run_a.id}/").status_code == 404
    assert (
        client_b.post(f"/api/v1/workflow-runs/{run_a.id}/status-check/", {}).status_code
        == 404
    )

    # Same-workspace non-owner peer also blocked from private conversation & run
    peer_client = APIClient()
    peer_client.force_authenticate(user=peer_a)
    assert peer_client.get(f"/api/v1/conversations/{conv_a.id}/").status_code == 404
    assert peer_client.get(f"/api/v1/workflow-runs/{run_a.id}/").status_code == 404
    assert (
        peer_client.post(
            f"/api/v1/workflow-runs/{run_a.id}/status-check/", {}
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_reload_conversation_returns_pending_prompt_and_workflow_state():
    setup = setup_demo_workspace("reload-state")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
        title="Reload Test",
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "cmp_1", "name": "Spring Launch"},
                    {"id": "cmp_2", "name": "Autumn Push"},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        outcome = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="tok-reload",
            http_client=http_client,
            resolver=public_resolver,
        )

    assert outcome.run.status == "waiting_input"

    client = APIClient()
    client.force_authenticate(user=setup["user"])
    resp = client.get(f"/api/v1/conversations/{conv.id}/")
    assert resp.status_code == 200
    payload = resp.data["data"]
    assert payload["active_workflow_run"]["id"] == outcome.run.id
    assert payload["active_workflow_run"]["status"] == "waiting_input"
    assert payload["pending_prompt"]["step_id"] == "select_campaign"
    options = payload["pending_prompt"]["fields"][0]["options"]
    assert [opt["id"] for opt in options] == ["cmp_1", "cmp_2"]


@pytest.mark.django_db
def test_openai_chat_completions_adapter_supports_json_and_async_sse(monkeypatch):
    setup = setup_demo_workspace("oai-adapter")
    user = setup["user"]

    fake_client = FakeOpenAIClient(
        [
            make_openai_completion(content="Hello from JSON adapter!"),
            make_openai_completion(content="Hello from SSE stream!"),
        ]
    )
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=fake_client),
    )

    # Unauthenticated blocked
    assert (
        APIClient()
        .post(
            "/v1/chat/completions",
            {"messages": [{"role": "user", "content": "hi"}]},
        )
        .status_code
        == 401
    )

    client = APIClient()
    client.force_authenticate(user=user)

    # Non-streaming JSON mode
    json_resp = client.post(
        "/v1/chat/completions",
        {
            "model": "gpt-4o-mini",
            "assistant_id": setup["assistant"].id,
            "messages": [{"role": "user", "content": "Say hello"}],
            "stream": False,
        },
    )
    assert json_resp.status_code == 200
    assert json_resp.data["object"] == "chat.completion"
    assert (
        json_resp.data["choices"][0]["message"]["content"] == "Hello from JSON adapter!"
    )
    conv_id = json_resp.data["conversation_id"]
    assert Conversation.objects.filter(pk=conv_id, owner=user).exists()

    # Streaming ASGI SSE mode reusing conversation_id
    sse_resp = client.post(
        "/v1/chat/completions",
        {
            "model": "gpt-4o-mini",
            "conversation_id": conv_id,
            "messages": [{"role": "user", "content": "Stream hello"}],
            "stream": True,
        },
        HTTP_ACCEPT="text/event-stream",
    )
    assert sse_resp.status_code == 200
    assert sse_resp["Content-Type"].startswith("text/event-stream")
    assert sse_resp.is_async is True
    raw_sse = b"".join(collect_async_stream(sse_resp)).decode("utf-8")
    assert "chat.completion.chunk" in raw_sse
    assert "Hello from SSE stream!" in raw_sse
    assert "data: [DONE]" in raw_sse


@pytest.mark.django_db
def test_swagger_schema_documents_conversation_workflow_and_openai_endpoints():
    staff_user = UserFactory.create(
        email="swagger-admin@example.com", is_staff=True, is_superuser=True
    )
    client = APIClient()
    client.force_authenticate(user=staff_user)

    resp = client.get("/docs/?format=openapi")
    assert resp.status_code == 200
    schema = resp.json()
    paths = schema.get("paths", {})
    assert "/api/v1/conversations/" in paths
    assert "/api/v1/conversations/{conversation_id}/" in paths
    assert "/api/v1/conversations/{conversation_id}/turns/" in paths
    assert "/api/v1/workflow-runs/{run_id}/" in paths
    assert "/api/v1/workflow-runs/{run_id}/status-check/" in paths
    assert "/v1/chat/completions" in paths
