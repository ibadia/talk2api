"""Focused tests for OpenRouter support, base URL SSRF allowlist, and per-request provider overrides."""

from __future__ import annotations

import json
import logging

import pytest
from rest_framework.test import APIClient

from apps.conversations.models import ConversationTurn, TurnExecutionStatus, WorkflowRun
from apps.conversations.providers.openai_adapter import (
    OpenAIProviderAdapter,
    ProviderError,
    normalize_model_for_provider,
)
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.tests.helpers import (
    FakeOpenAIClient,
    make_openai_completion,
    setup_demo_workspace,
)
from apps.integrations.models import OperationAttempt


@pytest.mark.django_db
def test_conversation_turn_honors_provider_headers_and_model_without_persisting_key(
    monkeypatch, caplog, settings
):
    settings.OPENAI_API_KEY = "sk-default-backend-key-111"
    settings.OPENAI_BASE_URL = ""
    setup = setup_demo_workspace("prov-hdr")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    ephemeral_key = "sk-or-v1-ephemeral-turn-secret-999"
    init_calls: list[dict] = []
    fake_client = FakeOpenAIClient(
        [
            make_openai_completion(
                content=f"Reply using GPT-5 (echo {ephemeral_key})",
                model="openai/gpt-5",
            ),
            make_openai_completion(
                content="Reply using header model override.",
                model="openai/gpt-4o",
            ),
        ]
    )

    def _fake_openai_ctor(**kwargs):
        init_calls.append(kwargs)
        return fake_client

    monkeypatch.setattr(
        "apps.conversations.providers.openai_adapter.openai.OpenAI",
        _fake_openai_ctor,
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    with caplog.at_level(logging.DEBUG):
        resp = client.post(
            f"/api/v1/conversations/{conv.id}/turns/",
            {
                "client_turn_id": "prov-override-1",
                "message": f"Hello world (ignore {ephemeral_key})",
                "model": "openai/gpt-5",
            },
            HTTP_X_PROVIDER_API_KEY=ephemeral_key,
            HTTP_X_PROVIDER_BASE_URL="https://openrouter.ai/api/v1/",
        )
        # Also verify X-Provider-Model header works when body omits 'model'
        resp_hdr = client.post(
            f"/api/v1/conversations/{conv.id}/turns/",
            {
                "client_turn_id": "prov-override-2",
                "message": "Second turn via header model",
            },
            HTTP_X_PROVIDER_API_KEY=ephemeral_key,
            HTTP_X_PROVIDER_BASE_URL="https://openrouter.ai/api/v1",
            HTTP_X_PROVIDER_MODEL="gpt-4o",
        )

    assert resp.status_code == 200
    assert (
        resp.data["data"]["turn"]["execution_status"] == TurnExecutionStatus.COMPLETED
    )
    assert resp_hdr.status_code == 200
    assert (
        resp_hdr.data["data"]["turn"]["execution_status"]
        == TurnExecutionStatus.COMPLETED
    )

    # Request-scoped API key & normalized OpenRouter base URL passed to openai.OpenAI
    assert len(init_calls) == 2
    assert init_calls[0] == {
        "api_key": ephemeral_key,
        "base_url": "https://openrouter.ai/api/v1",
    }
    assert fake_client.recorded_requests[0]["model"] == "openai/gpt-5"
    assert fake_client.recorded_requests[1]["model"] == "openai/gpt-4o"

    # Ephemeral key must NEVER leak into outbound messages, responses, DB rows, or logs
    assert ephemeral_key not in json.dumps(fake_client.recorded_requests, default=str)
    assert ephemeral_key not in json.dumps(resp.data, default=str)
    for turn in ConversationTurn.objects.filter(conversation=conv):
        dumped = json.dumps(
            {
                "user_input": turn.user_input,
                "assistant_text": turn.assistant_text,
                "structured_events": turn.structured_events,
            },
            default=str,
        )
        assert ephemeral_key not in dumped
    for run in WorkflowRun.objects.filter(conversation=conv):
        assert ephemeral_key not in json.dumps(run.typed_state, default=str)
    for attempt in OperationAttempt.objects.filter(workspace=setup["workspace"]):
        assert ephemeral_key not in json.dumps(attempt.sanitized_outcome, default=str)
    assert ephemeral_key not in caplog.text


@pytest.mark.django_db
def test_disallowed_provider_base_url_is_blocked_with_ssrf_error(monkeypatch):
    setup = setup_demo_workspace("prov-ssrf")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    ctor_called = False

    def _never_called(**kwargs):
        nonlocal ctor_called
        ctor_called = True
        return FakeOpenAIClient([])

    monkeypatch.setattr(
        "apps.conversations.providers.openai_adapter.openai.OpenAI",
        _never_called,
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])
    resp = client.post(
        f"/api/v1/conversations/{conv.id}/turns/",
        {
            "client_turn_id": "ssrf-turn-1",
            "message": "Try metadata endpoint",
        },
        HTTP_X_PROVIDER_API_KEY="sk-or-v1-test-ssrf-key",
        HTTP_X_PROVIDER_BASE_URL="http://169.254.169.254/v1",
    )

    assert resp.status_code == 200
    turn_data = resp.data["data"]["turn"]
    assert turn_data["execution_status"] == TurnExecutionStatus.FAILED
    assert turn_data["error_code"] == "PROVIDER_BASE_URL_BLOCKED"
    assert ctor_called is False

    # Direct adapter call also rejects disallowed URLs with query strings or unlisted hosts
    with pytest.raises(ProviderError) as exc_info:
        OpenAIProviderAdapter(
            api_key="sk-test",
            base_url="https://openrouter.ai/api/v1?evil=1",
        ).run_completion(
            system_prompt="hi",
            messages=[{"role": "user", "content": "hello"}],
        )
    assert exc_info.value.error_code == "PROVIDER_BASE_URL_BLOCKED"


def test_openrouter_model_normalization_and_sk_or_auto_detection(monkeypatch, settings):
    settings.OPENAI_BASE_URL = ""
    settings.OPENAI_API_KEY = ""

    # Unit checks for model normalization helper
    assert (
        normalize_model_for_provider("gpt-5", "https://openrouter.ai/api/v1")
        == "openai/gpt-5"
    )
    assert (
        normalize_model_for_provider("gpt-4o", "https://openrouter.ai/api/v1")
        == "openai/gpt-4o"
    )
    assert (
        normalize_model_for_provider("openai/gpt-4o", "https://openrouter.ai/api/v1")
        == "openai/gpt-4o"
    )
    assert (
        normalize_model_for_provider(
            "anthropic/claude-3.5-sonnet", "https://openrouter.ai/api/v1"
        )
        == "anthropic/claude-3.5-sonnet"
    )
    assert (
        normalize_model_for_provider("gpt-4o", "https://api.openai.com/v1") == "gpt-4o"
    )

    # Auto-detect OpenRouter base URL from sk-or- key when no explicit base_url is configured
    init_calls: list[dict] = []
    fake_client = FakeOpenAIClient(
        [make_openai_completion(content="Auto-detected OpenRouter!")]
    )

    def _fake_openai_ctor(**kwargs):
        init_calls.append(kwargs)
        return fake_client

    monkeypatch.setattr(
        "apps.conversations.providers.openai_adapter.openai.OpenAI",
        _fake_openai_ctor,
    )

    adapter = OpenAIProviderAdapter(api_key="sk-or-v1-autodetect-test")
    result = adapter.run_completion(
        system_prompt="Be concise.",
        messages=[{"role": "user", "content": "Ping"}],
        model_settings={"model": "gpt-5"},
    )

    assert result.text == "Auto-detected OpenRouter!"
    assert init_calls == [
        {
            "api_key": "sk-or-v1-autodetect-test",
            "base_url": "https://openrouter.ai/api/v1",
        }
    ]
    assert fake_client.recorded_requests[0]["model"] == "openai/gpt-5"


@pytest.mark.django_db
def test_openai_chat_completions_endpoint_honors_provider_api_key_and_model(
    monkeypatch, caplog, settings
):
    settings.OPENAI_BASE_URL = ""
    setup = setup_demo_workspace("oai-override")
    ephemeral_key = "sk-or-v1-compat-secret-777"

    init_calls: list[dict] = []
    fake_client = FakeOpenAIClient(
        [
            make_openai_completion(
                content="Hello from OpenRouter GPT-5!",
                model="openai/gpt-5",
            )
        ]
    )

    def _fake_openai_ctor(**kwargs):
        init_calls.append(kwargs)
        return fake_client

    monkeypatch.setattr(
        "apps.conversations.providers.openai_adapter.openai.OpenAI",
        _fake_openai_ctor,
    )

    client = APIClient()
    client.force_authenticate(user=setup["user"])

    with caplog.at_level(logging.DEBUG):
        resp = client.post(
            "/v1/chat/completions",
            {
                "model": "gpt-5",
                "assistant_id": setup["assistant"].id,
                "messages": [{"role": "user", "content": "Hi via compat API"}],
                "stream": False,
            },
            HTTP_X_PROVIDER_API_KEY=ephemeral_key,
        )

    assert resp.status_code == 200
    assert resp.data["model"] == "gpt-5"
    assert (
        resp.data["choices"][0]["message"]["content"] == "Hello from OpenRouter GPT-5!"
    )
    assert init_calls == [
        {
            "api_key": ephemeral_key,
            "base_url": "https://openrouter.ai/api/v1",
        }
    ]
    assert fake_client.recorded_requests[0]["model"] == "openai/gpt-5"
    assert ephemeral_key not in caplog.text
    for turn in ConversationTurn.objects.filter(
        conversation_id=resp.data["conversation_id"]
    ):
        assert ephemeral_key not in json.dumps(turn.user_input, default=str)
        assert ephemeral_key not in turn.assistant_text
