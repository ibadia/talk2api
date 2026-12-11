"""API, CORS, query-count, and Swagger 2.0 import tests for assistant and integration endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from django.conf import settings
from rest_framework.test import APIClient

from apps.conversations.services.workflow_publish_service import (
    publish_workflow_revision,
)
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    ImportedOperation,
    OperationActionPolicy,
    OperationExposureMode,
    SpecSourceType,
)
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    GrantSpec,
    publish_assistant_revision,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "fixtures" / "portable"


def _seed_published_assistant(workspace, actor, suffix: str = "1"):
    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name=f"API {suffix}",
        upstream_origin=f"https://api-{suffix}.acme-analytics.example",
    )
    rev, _, _ = import_spec_for_integration(
        integration,
        actor=actor,
        source_type=SpecSourceType.JSON,
        content=(FIXTURES_DIR / "demo_analytics_openapi_31.json").read_text(
            encoding="utf-8"
        ),
        activate=True,
    )
    ops = {
        op.operation_key: op for op in ImportedOperation.objects.filter(revision=rev)
    }
    assistant = Assistant.objects.create(
        workspace=workspace,
        name=f"Assistant {suffix}",
        description=f"Desc {suffix}",
    )
    publish_assistant_revision(
        assistant,
        actor=actor,
        system_prompt=f"Prompt {suffix}",
        model_settings={"model": "gpt-4o-mini"},
        grant_specs=[
            GrantSpec(
                imported_operation_id=ops["GET /api/v1/campaigns"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops[
                    "GET /api/v1/campaigns/{campaign_id}/channels"
                ].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["POST /api/v1/reports"].id,
                exposure_mode=OperationExposureMode.WORKFLOW_ONLY,
                action_policy=OperationActionPolicy.WRITE,
                require_confirmation=True,
            ),
            GrantSpec(
                imported_operation_id=ops["GET /api/v1/reports/{report_id}"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
        ],
    )
    wf_def = json.loads(
        (FIXTURES_DIR / "demo_report_workflow_v1.json").read_text(encoding="utf-8")
    )
    publish_workflow_revision(assistant, actor=actor, definition_dict=wf_def)
    return integration, assistant


@pytest.mark.django_db
def test_assistant_list_and_create_workspace_scoping_and_auth():
    ws_a = Organization.objects.create(name="WS A")
    ws_b = Organization.objects.create(name="WS B")
    user_a = UserFactory.create(email="asst-a@example.com")
    user_b = UserFactory.create(email="asst-b@example.com")
    superuser = UserFactory.create(
        email="asst-super@example.com", is_staff=True, is_superuser=True
    )
    ensure_workspace_membership(user_a, ws_a, role=WorkspaceRole.MEMBER)
    ensure_workspace_membership(user_b, ws_b, role=WorkspaceRole.MEMBER)

    assert APIClient().get("/api/v1/integrations/assistants/").status_code == 401

    _seed_published_assistant(ws_a, user_a, "a1")
    _seed_published_assistant(ws_b, user_b, "b1")

    client_a = APIClient()
    client_a.force_authenticate(user=user_a)

    # Create assistant in own workspace succeeds
    create_resp = client_a.post(
        "/api/v1/integrations/assistants/",
        {
            "workspace_id": ws_a.id,
            "name": "Draft Assistant",
            "description": "Not yet published",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.data["data"]
    assert created["name"] == "Draft Assistant"
    assert created["workspace_id"] == ws_a.id
    assert created["active_revision_id"] is None
    assert created["grants_count"] == 0
    assert created["workflows"] == []

    # Cross-workspace create denied with 403
    assert (
        client_a.post(
            "/api/v1/integrations/assistants/",
            {"workspace_id": ws_b.id, "name": "Forbidden"},
        ).status_code
        == 403
    )

    # Nonexistent workspace returns 404 for superuser
    su_client = APIClient()
    su_client.force_authenticate(user=superuser)
    assert (
        su_client.post(
            "/api/v1/integrations/assistants/",
            {"workspace_id": 999999, "name": "Missing WS"},
        ).status_code
        == 404
    )

    # List returns only WS A assistants with expected fields
    list_resp = client_a.get("/api/v1/integrations/assistants/")
    assert list_resp.status_code == 200
    items = list_resp.data["data"]
    assert len(items) == 2
    assert list_resp.data["pagination"]["count"] == 2
    by_name = {item["name"]: item for item in items}
    published = by_name["Assistant a1"]
    assert published["active_revision_version"] == 1
    assert published["system_prompt"] == "Prompt a1"
    assert published["model_settings"] == {"model": "gpt-4o-mini"}
    assert published["grants_count"] == 4
    assert len(published["workflows"]) == 1
    assert published["workflows"][0]["workflow_key"] == "demo_create_report_v1"
    assert published["workflows"][0]["version_number"] == 1

    # Filtering by unauthorized workspace returns 403
    assert (
        client_a.get(
            f"/api/v1/integrations/assistants/?workspace_id={ws_b.id}"
        ).status_code
        == 403
    )


@pytest.mark.django_db
def test_assistant_detail_returns_active_revision_grants_and_workflows():
    ws_a = Organization.objects.create(name="Detail WS A")
    ws_b = Organization.objects.create(name="Detail WS B")
    user_a = UserFactory.create(email="detail-a@example.com")
    user_b = UserFactory.create(email="detail-b@example.com")
    ensure_workspace_membership(user_a, ws_a, role=WorkspaceRole.MEMBER)
    ensure_workspace_membership(user_b, ws_b, role=WorkspaceRole.MEMBER)

    integration, assistant = _seed_published_assistant(ws_a, user_a, "det")
    unpublished = Assistant.objects.create(workspace=ws_a, name="Unpublished Bot")

    client_a = APIClient()
    client_a.force_authenticate(user=user_a)

    resp = client_a.get(f"/api/v1/integrations/assistants/{assistant.id}/")
    assert resp.status_code == 200
    data = resp.data["data"]
    assert data["id"] == assistant.id
    assert data["workspace_id"] == ws_a.id
    assert data["active_revision"]["version_number"] == 1
    assert data["active_revision"]["system_prompt"] == "Prompt det"
    assert data["active_revision"]["published_at"] is not None
    assert len(data["operation_grants"]) == 4
    first_grant = data["operation_grants"][0]
    assert first_grant["integration_id"] == integration.id
    assert "operation_key" in first_grant
    assert "public_name" in first_grant
    assert "exposure_mode" in first_grant
    assert "action_policy" in first_grant
    assert "require_confirmation" in first_grant
    assert "is_enabled" in first_grant
    assert len(data["workflows"]) == 1
    assert data["workflows"][0]["workflow_key"] == "demo_create_report_v1"
    assert isinstance(data["workflows"][0]["definition"], dict)

    # Unpublished assistant returns empty grants and null active_revision
    unpub_resp = client_a.get(f"/api/v1/integrations/assistants/{unpublished.id}/")
    assert unpub_resp.status_code == 200
    assert unpub_resp.data["data"]["active_revision"] is None
    assert unpub_resp.data["data"]["operation_grants"] == []

    # Cross-workspace caller receives 404
    client_b = APIClient()
    client_b.force_authenticate(user=user_b)
    assert (
        client_b.get(f"/api/v1/integrations/assistants/{assistant.id}/").status_code
        == 404
    )


@pytest.mark.django_db
def test_assistant_list_query_count_is_constant_no_n_plus_1(django_assert_num_queries):
    ws = Organization.objects.create(name="QueryCount WS")
    user = UserFactory.create(email="qc-asst@example.com")
    ensure_workspace_membership(user, ws, role=WorkspaceRole.ADMIN)

    client = APIClient()
    client.force_authenticate(user=user)

    for i in range(2):
        _seed_published_assistant(ws, user, f"q{i}")

    with django_assert_num_queries(4):
        resp_small = client.get("/api/v1/integrations/assistants/")
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]) == 2

    for i in range(2, 8):
        _seed_published_assistant(ws, user, f"q{i}")

    with django_assert_num_queries(4):
        resp_large = client.get("/api/v1/integrations/assistants/")
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == 8


@pytest.mark.django_db
def test_cors_settings_allow_frontend_origins_and_upstream_auth_headers():
    assert "http://localhost:3000" in settings.CORS_ALLOWED_ORIGINS
    assert "http://127.0.0.1:3000" in settings.CORS_ALLOWED_ORIGINS
    allow_headers = [h.lower() for h in settings.CORS_ALLOW_HEADERS]
    assert "x-upstream-authorization" in allow_headers
    assert "x-trace-id" in allow_headers

    client = APIClient()
    preflight = client.options(
        "/api/v1/integrations/assistants/",
        HTTP_ORIGIN="http://localhost:3000",
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
            "authorization, x-upstream-authorization, x-trace-id"
        ),
    )
    assert preflight.status_code == 200
    allowed = preflight["Access-Control-Allow-Headers"].lower()
    assert "x-upstream-authorization" in allowed
    assert "x-trace-id" in allowed


@pytest.mark.django_db
def test_import_spec_api_supports_swagger2_conversion_flag():
    ws = Organization.objects.create(name="Swagger2 API WS")
    admin_user = UserFactory.create(
        email="sw2-admin@example.com", is_staff=True, is_superuser=True
    )
    ensure_workspace_membership(admin_user, ws, role=WorkspaceRole.OWNER)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name="Swagger 2 API",
        upstream_origin="https://legacy.example.com",
    )

    swagger2_payload = json.dumps(
        {
            "swagger": "2.0",
            "info": {"title": "Legacy", "version": "1.0"},
            "host": "legacy.example.com",
            "basePath": "/",
            "schemes": ["https"],
            "paths": {
                "/ping": {
                    "get": {
                        "operationId": "ping",
                        "responses": {"200": {"description": "OK"}},
                    }
                }
            },
        }
    )

    client = APIClient()
    client.force_authenticate(user=admin_user)

    # Explicit convert_swagger2=False rejects Swagger 2.0
    reject_resp = client.post(
        f"/api/v1/integrations/{integration.id}/import-spec/",
        {
            "source_type": "json",
            "content": swagger2_payload,
            "convert_swagger2": False,
        },
    )
    assert reject_resp.status_code == 400
    assert reject_resp.data["error"]["code"] == "SPEC_PARSE_ERROR"

    # Default convert_swagger2=True converts and imports cleanly
    accept_resp = client.post(
        f"/api/v1/integrations/{integration.id}/import-spec/",
        {
            "source_type": "json",
            "content": swagger2_payload,
            "activate": True,
        },
    )
    assert accept_resp.status_code == 201
    assert accept_resp.data["data"]["spec_revision"]["openapi_version"] == "3.0.3"

    # Swagger docs expose assistant list and detail endpoints
    docs = client.get("/docs/?format=openapi").json()["paths"]
    assert "/api/v1/integrations/assistants/" in docs
    assert "/api/v1/integrations/assistants/{assistant_id}/" in docs
