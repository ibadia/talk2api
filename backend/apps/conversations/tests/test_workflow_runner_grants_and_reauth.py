from __future__ import annotations

import httpx
import pytest

from apps.conversations.models import TurnExecutionStatus, WorkflowRunStatus
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.services.workflow_publish_service import (
    WorkflowValidationError,
    publish_workflow_revision,
)
from apps.conversations.services.workflow_runner_service import (
    start_or_resume_workflow_run,
)
from apps.conversations.tests.helpers import (
    load_workflow_fixture,
    public_resolver,
    setup_demo_workspace,
)
from apps.integrations.models import OperationGrant
from apps.integrations.services.publish_service import revoke_operation_grant


@pytest.mark.django_db
def test_invalid_and_ambiguous_selection_keeps_workflow_in_waiting_input():
    setup = setup_demo_workspace("wf-ambig")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "cmp_1", "name": "Holiday"},
                    {"id": "cmp_2", "name": "Holiday"},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        o1 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="tok-ambig",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o1.run.status == WorkflowRunStatus.WAITING_INPUT

        # Ambiguous label stays in WAITING_INPUT with validation_errors
        o2 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o1.run,
            user_input={"campaign_id": "Holiday"},
            upstream_bearer_token="tok-ambig",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o2.run.status == WorkflowRunStatus.WAITING_INPUT
        assert o2.run.current_step == "select_campaign"
        assert o2.run.pending_prompt["validation_errors"]
        assert "Ambiguous selection" in o2.run.pending_prompt["validation_errors"][0]

        # Non-existent option stays in WAITING_INPUT
        o3 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o2.run,
            user_input={"campaign_id": "cmp_999"},
            upstream_bearer_token="tok-ambig",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o3.run.status == WorkflowRunStatus.WAITING_INPUT
        assert "Invalid selection" in o3.run.pending_prompt["validation_errors"][0]


@pytest.mark.django_db
def test_mid_run_grant_revocation_immediately_halts_open_workflow_run():
    setup = setup_demo_workspace("wf-revoke")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    channels_called = False

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal channels_called
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(200, json={"data": [{"id": "cmp_1", "name": "C1"}]})
        channels_called = True
        return httpx.Response(200, json={"data": []})

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        o1 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="tok-rev",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o1.run.status == WorkflowRunStatus.WAITING_INPUT

        # Admin revokes list_channels grant while the run is paused at select_campaign
        channels_grant = OperationGrant.objects.get(
            assistant_revision=setup["assistant_revision"],
            imported_operation=setup["ops"]["list_channels"],
        )
        revoke_operation_grant(channels_grant)

        o2 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o1.run,
            user_input={"campaign_id": "cmp_1"},
            upstream_bearer_token="tok-rev",
            http_client=http_client,
            resolver=public_resolver,
        )

    assert channels_called is False
    assert o2.run.status == WorkflowRunStatus.FAILED
    assert o2.error_code == "OPERATION_GRANT_REVOKED"
    assert any(
        ev.get("type") == "error" and ev.get("code") == "OPERATION_GRANT_REVOKED"
        for ev in o2.events
    )


@pytest.mark.django_db
def test_upstream_401_reauth_preserves_state_and_resumes_cleanly_with_fresh_token():
    setup = setup_demo_workspace("wf-reauth")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization")
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(200, json={"data": [{"id": "cmp_1", "name": "C1"}]})
        if request.url.path == "/api/v1/campaigns/cmp_1/channels":
            if auth == "Bearer expired-token":
                return httpx.Response(401, json={"error": "token_expired"})
            assert auth == "Bearer fresh-token"
            return httpx.Response(
                200, json={"data": [{"id": "ch_1", "name": "Meta Ads"}]}
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        o1 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="expired-token",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o1.run.status == WorkflowRunStatus.WAITING_INPUT

        # Selecting campaign invokes list_channels -> 401 -> REAUTH_REQUIRED
        o2 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o1.run,
            user_input={"campaign_id": "cmp_1"},
            upstream_bearer_token="expired-token",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o2.run.status == WorkflowRunStatus.REAUTH_REQUIRED
        assert o2.execution_status == TurnExecutionStatus.REAUTH_REQUIRED
        assert o2.run.current_step == "list_channels"
        assert o2.run.typed_state["campaign_id"] == "cmp_1"
        assert any(
            ev.get("type") == "error" and ev.get("code") == "UPSTREAM_AUTH_REQUIRED"
            for ev in o2.events
        )

        # Resume with fresh bearer token retries list_channels without losing campaign_id
        o3 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o2.run,
            upstream_bearer_token="fresh-token",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o3.run.status == WorkflowRunStatus.WAITING_INPUT
        assert o3.run.current_step == "select_channels_and_fields"
        assert o3.run.typed_state["campaign_id"] == "cmp_1"
        assert o3.run.typed_state["channels"] == [{"id": "ch_1", "name": "Meta Ads"}]


@pytest.mark.django_db
def test_ambiguous_mutation_timeout_enters_unknown_outcome_without_replay():
    setup = setup_demo_workspace("wf-timeout")
    conv = create_conversation(
        workspace=setup["workspace"],
        owner=setup["user"],
        assistant=setup["assistant"],
    )
    post_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if request.url.path == "/api/v1/campaigns":
            return httpx.Response(200, json={"data": [{"id": "cmp_1", "name": "C1"}]})
        if request.url.path == "/api/v1/campaigns/cmp_1/channels":
            return httpx.Response(200, json={"data": [{"id": "ch_1", "name": "Meta"}]})
        if request.method == "POST" and request.url.path == "/api/v1/reports":
            post_calls += 1
            raise httpx.ReadTimeout("Upstream timed out after write", request=request)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as http_client:
        o1 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            workflow_key="demo_create_report_v1",
            upstream_bearer_token="tok-to",
            http_client=http_client,
            resolver=public_resolver,
        )
        o2 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o1.run,
            user_input={"campaign_id": "cmp_1"},
            upstream_bearer_token="tok-to",
            http_client=http_client,
            resolver=public_resolver,
        )
        o3 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o2.run,
            user_input={
                "channel_ids": ["ch_1"],
                "date_range": {"start_date": "2026-11-01", "end_date": "2026-11-30"},
                "format": "pdf",
            },
            upstream_bearer_token="tok-to",
            http_client=http_client,
            resolver=public_resolver,
        )
        o4 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o3.run,
            confirmation_decision="confirm",
            upstream_bearer_token="tok-to",
            http_client=http_client,
            resolver=public_resolver,
        )

        assert o4.run.status == WorkflowRunStatus.UNKNOWN_OUTCOME
        assert o4.run.error_data["attempt_id"] is not None
        assert o4.run.error_data["trace_id"]
        assert o4.run.error_data["operation_key"] == "POST /api/v1/reports"
        assert post_calls == 1

        # Re-invoking run in UNKNOWN_OUTCOME MUST NOT silently replay POST
        o5 = start_or_resume_workflow_run(
            conv,
            actor=setup["user"],
            run=o4.run,
            upstream_bearer_token="tok-to",
            http_client=http_client,
            resolver=public_resolver,
        )
        assert o5.run.status == WorkflowRunStatus.UNKNOWN_OUTCOME
        assert post_calls == 1


@pytest.mark.django_db
def test_workflow_publish_validation_rejects_broken_refs_and_ungranted_ops():
    setup = setup_demo_workspace("wf-pubval", include_workflow=False)
    assistant = setup["assistant"]
    user = setup["user"]

    # 1. Broken transition target + unreachable step rejected
    broken_def = load_workflow_fixture()
    broken_def["steps"]["list_campaigns"]["next_step"] = "nonexistent_step"
    with pytest.raises(WorkflowValidationError) as exc_broken:
        publish_workflow_revision(assistant, actor=user, definition_dict=broken_def)
    codes = {e["code"] for e in exc_broken.value.errors}
    assert "missing_transition_target" in codes

    # 2. Ungranted operation rejected
    ungranted_def = load_workflow_fixture()
    ungranted_def["steps"]["list_campaigns"][
        "operation_key"
    ] = "GET /api/v1/not_granted"
    with pytest.raises(WorkflowValidationError) as exc_ungranted:
        publish_workflow_revision(assistant, actor=user, definition_dict=ungranted_def)
    assert any(e["code"] == "operation_not_granted" for e in exc_ungranted.value.errors)

    # 3. Valid publish increments version_number cleanly
    v1 = publish_workflow_revision(
        assistant, actor=user, definition_dict=load_workflow_fixture()
    )
    v2 = publish_workflow_revision(
        assistant, actor=user, definition_dict=load_workflow_fixture()
    )
    assert v1.version_number == 1
    assert v2.version_number == 2
    assert "POST /api/v1/reports" in v1.referenced_operation_keys
