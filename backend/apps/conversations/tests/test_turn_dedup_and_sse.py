from __future__ import annotations

import json
import warnings

import httpx
import pytest
from rest_framework.test import APIClient

from apps.conversations.api.renderers import EventStreamRenderer
from apps.conversations.models import ConversationTurn, WorkflowRun
from apps.conversations.providers.openai_adapter import OpenAIProviderAdapter
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.tests.helpers import (
    FakeOpenAIClient,
    collect_async_stream,
    make_openai_completion,
    public_resolver,
    setup_demo_workspace,
)


@pytest.mark.django_db
def test_duplicate_client_turn_id_does_not_replay_mutations_or_tool_calls(monkeypatch):
    setup = setup_demo_workspace("dedup-turn")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    upstream_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(
            200,
            json={"data": [{"id": "cmp_101", "name": "Spring Launch"}]},
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_handler))
    orig_exec = __import__(
        "apps.integrations.services.executor_service", fromlist=["execute_operation"]
    ).execute_operation

    def _patched_exec(context, **kwargs):
        kwargs["http_client"] = mock_http
        kwargs["resolver"] = public_resolver
        return orig_exec(context, **kwargs)

    monkeypatch.setattr(
        "apps.conversations.services.workflow_runner_service.execute_operation",
        _patched_exec,
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    first_resp = client.post(
        f"/api/v1/conversations/{conv.id}/turns/",
        {
            "client_turn_id": "turn-idem-1",
            "workflow_key": "demo_create_report_v1",
        },
        HTTP_X_UPSTREAM_AUTHORIZATION="Bearer tok-dedup-secret",
    )
    assert first_resp.status_code == 200
    assert first_resp.data["data"]["deduplicated"] is False
    assert upstream_calls == 1

    # Replay the exact same client_turn_id (simulating reconnect after disconnect)
    replay_resp = client.post(
        f"/api/v1/conversations/{conv.id}/turns/",
        {
            "client_turn_id": "turn-idem-1",
            "workflow_key": "demo_create_report_v1",
        },
        HTTP_X_UPSTREAM_AUTHORIZATION="Bearer tok-dedup-secret",
    )
    assert replay_resp.status_code == 200
    assert replay_resp.data["data"]["deduplicated"] is True
    assert upstream_calls == 1
    assert ConversationTurn.objects.filter(conversation=conv).count() == 1
    assert (
        replay_resp.data["data"]["turn"]["structured_events"]
        == first_resp.data["data"]["turn"]["structured_events"]
    )
    mock_http.close()


@pytest.mark.django_db
def test_turn_endpoint_streams_async_sse_without_sync_iterator_warnings(monkeypatch):
    setup = setup_demo_workspace("sse-stream")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    fake_client = FakeOpenAIClient([make_openai_completion(content="Streaming works!")])
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=fake_client),
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        resp = client.post(
            f"/api/v1/conversations/{conv.id}/turns/",
            {"client_turn_id": "sse-turn-1", "message": "Hi there"},
            HTTP_ACCEPT="text/event-stream",
        )
        assert resp.status_code == 200
        assert resp["Content-Type"].startswith("text/event-stream")
        assert resp["Cache-Control"] == "no-cache"
        assert resp.is_async is True
        chunks = collect_async_stream(resp)

    sync_iter_warnings = [
        w for w in caught if "synchronous iterators" in str(w.message).lower()
    ]
    assert sync_iter_warnings == []

    body = b"".join(chunks).decode("utf-8")
    assert "event: message.delta\n" in body
    assert "Streaming works!" in body
    assert "event: turn.completed\n" in body

    # Also works via ?stream=true query parameter
    resp_qs = client.post(
        f"/api/v1/conversations/{conv.id}/turns/?stream=true",
        {"client_turn_id": "sse-turn-1", "message": "Hi there"},
    )
    assert resp_qs.status_code == 200
    assert resp_qs.is_async is True
    assert b"event: turn.completed\n" in b"".join(collect_async_stream(resp_qs))


@pytest.mark.django_db
def test_turn_json_fallback_validation_and_event_stream_renderer_helpers(monkeypatch):
    setup = setup_demo_workspace("json-fallback")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    fake_client = FakeOpenAIClient([make_openai_completion(content="Plain JSON reply")])
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=fake_client),
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    # Empty turn payload rejected with 400
    bad_resp = client.post(
        f"/api/v1/conversations/{conv.id}/turns/",
        {"client_turn_id": "bad-1"},
    )
    assert bad_resp.status_code == 400

    # JSON fallback envelope
    ok_resp = client.post(
        f"/api/v1/conversations/{conv.id}/turns/",
        {"client_turn_id": "json-1", "message": "Hello JSON"},
        HTTP_ACCEPT="application/json",
    )
    assert ok_resp.status_code == 200
    assert ok_resp.data["data"]["turn"]["assistant_text"] == "Plain JSON reply"
    assert ok_resp.data["data"]["turn"]["execution_status"] == "completed"

    # EventStreamRenderer handles dict/str/bytes cleanly
    renderer = EventStreamRenderer()
    assert renderer.render(b"raw") == b"raw"
    assert renderer.render("text") == b"text"
    err_frame = renderer.render({"error": "bad"}).decode("utf-8")
    assert err_frame.startswith("event: error\ndata: ")
    parsed = json.loads(err_frame.split("data: ", 1)[1].strip())
    assert parsed == {"error": "bad"}


@pytest.mark.django_db
def test_parallel_conversations_remain_isolated_for_turns_and_workflows(monkeypatch):
    setup = setup_demo_workspace("parallel-conv")
    conv_1 = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
        title="Conv 1",
    )
    conv_2 = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
        title="Conv 2",
    )

    fake_client = FakeOpenAIClient(
        [
            make_openai_completion(content="Reply for Conv 1"),
            make_openai_completion(content="Reply for Conv 2"),
        ]
    )
    monkeypatch.setattr(
        "apps.conversations.services.chat_service.OpenAIProviderAdapter",
        lambda: OpenAIProviderAdapter(client=fake_client),
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    # Same client_turn_id in different conversations must NOT collide
    r1 = client.post(
        f"/api/v1/conversations/{conv_1.id}/turns/",
        {"client_turn_id": "shared-id-1", "message": "Message 1"},
    )
    r2 = client.post(
        f"/api/v1/conversations/{conv_2.id}/turns/",
        {"client_turn_id": "shared-id-1", "message": "Message 2"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.data["data"]["deduplicated"] is False
    assert r2.data["data"]["deduplicated"] is False
    assert r1.data["data"]["turn"]["assistant_text"] == "Reply for Conv 1"
    assert r2.data["data"]["turn"]["assistant_text"] == "Reply for Conv 2"
    assert ConversationTurn.objects.filter(conversation=conv_1).count() == 1
    assert ConversationTurn.objects.filter(conversation=conv_2).count() == 1
    assert WorkflowRun.objects.filter(conversation=conv_1).count() == 0
    assert WorkflowRun.objects.filter(conversation=conv_2).count() == 0
