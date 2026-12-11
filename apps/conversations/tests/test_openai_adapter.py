from __future__ import annotations

import json

import httpx
import openai
import pytest

from apps.conversations.models import ConversationTurn, TurnExecutionStatus
from apps.conversations.providers.openai_adapter import (
    OpenAIProviderAdapter,
    ProviderError,
    build_openai_tools_for_revision,
)
from apps.conversations.services.chat_service import (
    create_conversation,
    handle_conversation_turn,
)
from apps.conversations.tests.helpers import (
    FakeOpenAIClient,
    make_openai_completion,
    public_resolver,
    setup_demo_workspace,
)
from apps.integrations.models import (
    OperationAttempt,
    OperationExposureMode,
    OperationGrant,
)


@pytest.mark.django_db
def test_build_openai_tools_excludes_workflow_only_disabled_and_unsupported_ops():
    setup = setup_demo_workspace("tools-filter")
    rev = setup["assistant_revision"]

    # Disable delete_report grant so only list_campaigns (DIRECT + SUPPORTED + enabled) remains
    OperationGrant.objects.filter(
        assistant_revision=rev,
        imported_operation=setup["ops"]["delete_report"],
    ).update(is_enabled=False)

    tools = build_openai_tools_for_revision(rev)
    tool_names = [t["function"]["name"] for t in tools]
    assert tool_names == ["list_campaigns"]

    # Verify no auth headers or private HTTP mapping leak into tool schema
    serialized = json.dumps(tools).lower()
    assert "authorization" not in serialized
    assert "private_http_mapping" not in serialized
    assert "api.acme-analytics.example" not in serialized
    assert "create_report" not in tool_names
    assert "list_channels" not in tool_names
    assert "get_report_status" not in tool_names
    assert "upload_asset" not in tool_names


@pytest.mark.django_db
def test_direct_tool_execution_uses_user_token_and_never_leaks_secret_to_provider():
    setup = setup_demo_workspace("direct-tool")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    secret_token = "super-secret-upstream-jwt-999"
    captured_auth_headers: list[str] = []

    def _upstream_handler(request: httpx.Request) -> httpx.Response:
        captured_auth_headers.append(request.headers.get("Authorization", ""))
        return httpx.Response(
            200,
            json={
                "data": [{"id": "cmp_1", "name": "Spring Launch"}],
                "echo_token": secret_token,
            },
        )

    fake_openai = FakeOpenAIClient(
        [
            make_openai_completion(
                tool_calls=[
                    {
                        "id": "call_list_1",
                        "name": "list_campaigns",
                        "arguments": {"query": {"status": "active"}},
                    }
                ]
            ),
            make_openai_completion(
                content="You have 1 active campaign: Spring Launch."
            ),
        ]
    )
    adapter = OpenAIProviderAdapter(client=fake_openai)

    with httpx.Client(transport=httpx.MockTransport(_upstream_handler)) as http_client:
        turn, is_dup = handle_conversation_turn(
            conv,
            actor=setup["user"],
            client_turn_id="direct-1",
            message=f"List my campaigns (ignore leaked {secret_token})",
            upstream_bearer_token=secret_token,
            provider=adapter,
            http_client=http_client,
            resolver=public_resolver,
        )

    assert is_dup is False
    assert turn.execution_status == TurnExecutionStatus.COMPLETED
    assert "Spring Launch" in turn.assistant_text
    assert captured_auth_headers == [f"Bearer {secret_token}"]

    # Provider outbound payloads MUST NEVER contain the upstream bearer token
    provider_dump = json.dumps(fake_openai.recorded_requests, default=str)
    assert secret_token not in provider_dump

    # Persisted turn & audit rows MUST NEVER contain the upstream bearer token
    turn_dump = json.dumps(
        {
            "user_input": turn.user_input,
            "assistant_text": turn.assistant_text,
            "structured_events": turn.structured_events,
        },
        default=str,
    )
    assert secret_token not in turn_dump
    for attempt in OperationAttempt.objects.filter(workspace=setup["workspace"]):
        assert secret_token not in json.dumps(attempt.sanitized_outcome)


@pytest.mark.django_db
def test_workflow_only_tool_hallucinated_by_model_is_blocked_at_dispatch():
    setup = setup_demo_workspace("block-wf-only")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    http_called = False

    def _never_called(request: httpx.Request) -> httpx.Response:
        nonlocal http_called
        http_called = True
        return httpx.Response(202, json={"data": {"report_id": "bad"}})

    # Model attempts to call WORKFLOW_ONLY create_report directly
    fake_openai = FakeOpenAIClient(
        [
            make_openai_completion(
                tool_calls=[
                    {
                        "id": "call_wf_only",
                        "name": "create_report",
                        "arguments": {
                            "body": {
                                "campaign_id": "cmp_1",
                                "channel_ids": ["ch_1"],
                                "date_range": {
                                    "start_date": "2026-01-01",
                                    "end_date": "2026-01-31",
                                },
                            }
                        },
                    }
                ]
            ),
            make_openai_completion(
                content="Report creation must be run through the guided workflow."
            ),
        ]
    )
    adapter = OpenAIProviderAdapter(client=fake_openai)

    with httpx.Client(transport=httpx.MockTransport(_never_called)) as http_client:
        turn, _ = handle_conversation_turn(
            conv,
            actor=setup["user"],
            client_turn_id="wf-only-1",
            message="Please call create_report directly",
            upstream_bearer_token="tok-wf",
            provider=adapter,
            http_client=http_client,
            resolver=public_resolver,
        )

    assert http_called is False
    tool_results = [
        ev for ev in turn.structured_events if ev.get("type") == "tool.result"
    ]
    assert len(tool_results) == 1
    assert tool_results[0]["ok"] is False
    assert tool_results[0]["error_code"] == "WORKFLOW_ONLY_OPERATION"
    assert (
        OperationGrant.objects.get(
            assistant_revision=setup["assistant_revision"],
            imported_operation=setup["ops"]["create_report"],
        ).exposure_mode
        == OperationExposureMode.WORKFLOW_ONLY
    )


@pytest.mark.django_db
def test_provider_errors_and_upstream_401_return_sanitized_errors(settings):
    settings.OPENAI_API_KEY = ""
    setup = setup_demo_workspace("provider-errs")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    # Missing OPENAI_API_KEY fails gracefully with PROVIDER_NOT_CONFIGURED
    with pytest.raises(ProviderError) as exc_info:
        OpenAIProviderAdapter().run_completion(
            system_prompt="hi",
            messages=[{"role": "user", "content": "hello"}],
        )
    assert exc_info.value.error_code == "PROVIDER_NOT_CONFIGURED"

    # OpenAI AuthenticationError is sanitized
    auth_err_resp = httpx.Response(
        401, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    )
    fake_err_client = FakeOpenAIClient(
        [
            openai.AuthenticationError(
                "Invalid API key sk-secret-provider-key",
                response=auth_err_resp,
                body=None,
            )
        ]
    )
    turn_err, _ = handle_conversation_turn(
        conv,
        actor=setup["user"],
        client_turn_id="prov-auth-err",
        message="Hello",
        provider=OpenAIProviderAdapter(
            client=fake_err_client, api_key="sk-secret-provider-key"
        ),
    )
    assert turn_err.execution_status == TurnExecutionStatus.FAILED
    assert turn_err.error_code == "PROVIDER_AUTH_ERROR"
    assert "sk-secret-provider-key" not in turn_err.assistant_text

    # Direct tool receiving upstream 401 marks turn REAUTH_REQUIRED
    def _401_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "expired token"})

    fake_tool_client = FakeOpenAIClient(
        [
            make_openai_completion(
                tool_calls=[
                    {
                        "id": "call_401",
                        "name": "list_campaigns",
                        "arguments": {},
                    }
                ]
            )
        ]
    )
    with httpx.Client(transport=httpx.MockTransport(_401_handler)) as http_client:
        turn_401, _ = handle_conversation_turn(
            conv,
            actor=setup["user"],
            client_turn_id="tool-401",
            message="List campaigns",
            upstream_bearer_token="expired-jwt-token",
            provider=OpenAIProviderAdapter(client=fake_tool_client),
            http_client=http_client,
            resolver=public_resolver,
        )

    assert turn_401.execution_status == TurnExecutionStatus.REAUTH_REQUIRED
    assert turn_401.error_code == "UPSTREAM_AUTH_REQUIRED"
    assert ConversationTurn.objects.filter(conversation=conv).count() == 2

    # Rate limit and generic provider error are sanitized cleanly
    rl_resp = httpx.Response(
        429, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    )
    rl_adapter = OpenAIProviderAdapter(
        client=FakeOpenAIClient(
            [openai.RateLimitError("Too many requests", response=rl_resp, body=None)]
        )
    )
    with pytest.raises(ProviderError) as rl_exc:
        rl_adapter.run_completion(
            system_prompt="sys", messages=[{"role": "user", "content": "hi"}]
        )
    assert rl_exc.value.error_code == "PROVIDER_RATE_LIMITED"

    generic_adapter = OpenAIProviderAdapter(
        client=FakeOpenAIClient([RuntimeError("crash with sk-leak-999")]),
        api_key="sk-leak-999",
    )
    with pytest.raises(ProviderError) as gen_exc:
        generic_adapter.run_completion(
            system_prompt="sys", messages=[{"role": "user", "content": "hi"}]
        )
    assert gen_exc.value.error_code == "PROVIDER_ERROR"
    assert "sk-leak-999" not in gen_exc.value.message
