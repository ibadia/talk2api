from __future__ import annotations

import copy
import json
import socket
from pathlib import Path

import httpx
import pytest
import yaml
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.integrations.models import (
    ApiIntegration,
    ImportedOperation,
    IntegrationAuthMode,
    SpecSourceType,
)
from apps.integrations.services.import_service import (
    IntegrationImportError,
    activate_spec_revision,
    import_spec_for_integration,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership

FIXTURE_PATH = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "portable"
    / "demo_analytics_openapi_31.json"
)


def _public_resolver(hostname, port, type=socket.SOCK_STREAM):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def test_import_json_and_yaml_specs_persist_operations_and_tool_descriptors():
    workspace = Organization.objects.create(name="Import WS")
    admin_user = UserFactory.create(email="import-admin@example.com")
    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name="Acme Analytics API",
        upstream_origin="HTTPS://API.ACME-ANALYTICS.EXAMPLE:443/v1/ignored?x=1",
    )
    assert integration.upstream_origin == "https://api.acme-analytics.example"

    raw_json = FIXTURE_PATH.read_text(encoding="utf-8")
    rev_json, diff_json, created_json = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=raw_json,
        activate=True,
    )

    assert created_json is True
    assert rev_json.openapi_version == "3.1.0"
    assert len(diff_json.added) == 6
    assert integration.active_spec_revision_id == rev_json.id

    ops = list(ImportedOperation.objects.filter(revision=rev_json))
    assert len(ops) == 6
    descriptor = ops[0].to_tool_descriptor()
    assert descriptor.operation_key == ops[0].operation_key
    assert descriptor.format_version == "1.0"

    # Modify spec slightly and import as YAML without auto-activating
    spec_dict = json.loads(raw_json)
    spec_dict["info"]["version"] = "1.1.0"
    yaml_text = yaml.safe_dump(spec_dict)
    rev_yaml, _diff_yaml, created_yaml = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.YAML,
        content=yaml_text,
        activate=False,
    )
    assert created_yaml is True
    assert integration.active_spec_revision_id == rev_json.id

    activate_spec_revision(integration, rev_yaml)
    integration.refresh_from_db()
    assert integration.active_spec_revision_id == rev_yaml.id

    other_integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name="Other API",
        upstream_origin="https://other.example.com",
    )
    with pytest.raises(IntegrationImportError) as exc_info:
        activate_spec_revision(other_integration, rev_yaml)
    assert exc_info.value.error_code == "REVISION_MISMATCH"


def test_import_swagger_html_and_remote_url_with_sanitized_locator_and_ssrf():
    workspace = Organization.objects.create(name="Swagger WS")
    admin_user = UserFactory.create(email="swagger-admin@example.com")
    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name="Swagger API",
        upstream_origin="https://docs.acme-analytics.example",
    )
    spec_text = FIXTURE_PATH.read_text(encoding="utf-8")

    # 1. Inline Swagger UI HTML
    inline_html = (
        "<html><body><script>"
        f"SwaggerUIBundle({{ spec: {spec_text} }});"
        "</script></body></html>"
    )
    rev_inline, _, created = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.SWAGGER_HTML,
        content=inline_html,
    )
    assert created is True
    assert rev_inline.source_type == SpecSourceType.SWAGGER_HTML

    # 2. Remote URL returning Swagger HTML pointing to spec JSON + query token stripping
    spec_v2 = json.loads(spec_text)
    spec_v2["info"]["version"] = "2.0.0"

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/docs":
            html = (
                "<script>SwaggerUIBundle({ url: '/openapi.json?api_key=secret123' });"
                "</script>"
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=spec_v2)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "https://127.0.0.1/secret"})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport) as client:
        rev_url, _, created_url = import_spec_for_integration(
            integration,
            actor=admin_user,
            source_type=SpecSourceType.URL,
            source_url="https://docs.acme-analytics.example/docs?token=topsecret",
            http_client=client,
            resolver=_public_resolver,
        )
        assert created_url is True
        assert (
            rev_url.sanitized_source_locator
            == "https://docs.acme-analytics.example/openapi.json"
        )
        assert "secret" not in rev_url.sanitized_source_locator

        with pytest.raises(IntegrationImportError) as redirect_exc:
            import_spec_for_integration(
                integration,
                actor=admin_user,
                source_type=SpecSourceType.URL,
                source_url="https://docs.acme-analytics.example/redirect",
                http_client=client,
                resolver=_public_resolver,
            )
        assert redirect_exc.value.error_code == "REDIRECT_NOT_ALLOWED"

        # Swagger HTML content referencing external spec URL resolved via source_base_url
        rev_html_url, _, created_html_url = import_spec_for_integration(
            integration,
            actor=admin_user,
            source_type=SpecSourceType.SWAGGER_HTML,
            content="<script>SwaggerUIBundle({ url: '/openapi.json' });</script>",
            source_base_url="https://docs.acme-analytics.example/docs",
            http_client=client,
            resolver=_public_resolver,
        )
        assert created_html_url is False
        assert rev_html_url.id == rev_url.id

        # HTTP 404 from remote spec URL
        with pytest.raises(IntegrationImportError) as fail_exc:
            import_spec_for_integration(
                integration,
                actor=admin_user,
                source_type=SpecSourceType.URL,
                source_url="https://docs.acme-analytics.example/missing",
                http_client=client,
                resolver=_public_resolver,
            )
        assert fail_exc.value.error_code == "SPEC_FETCH_FAILED"

    # Remote timeout and oversized spec handling
    def _error_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(200, content=b"a" * (2 * 1024 * 1024 + 10))

    with httpx.Client(transport=httpx.MockTransport(_error_handler)) as err_client:
        with pytest.raises(IntegrationImportError) as to_exc:
            import_spec_for_integration(
                integration,
                actor=admin_user,
                source_type=SpecSourceType.URL,
                source_url="https://docs.acme-analytics.example/timeout",
                http_client=err_client,
                resolver=_public_resolver,
            )
        assert to_exc.value.error_code == "SPEC_FETCH_TIMEOUT"

        with pytest.raises(IntegrationImportError) as size_exc:
            import_spec_for_integration(
                integration,
                actor=admin_user,
                source_type=SpecSourceType.URL,
                source_url="https://docs.acme-analytics.example/huge",
                http_client=err_client,
                resolver=_public_resolver,
            )
        assert size_exc.value.error_code == "SPEC_SIZE_LIMIT"

    # Validation errors on bad source_type / missing content / invalid JSON
    with pytest.raises(IntegrationImportError) as bad_type:
        import_spec_for_integration(
            integration, actor=admin_user, source_type="xml", content="<api/>"
        )
    assert bad_type.value.error_code == "INVALID_SOURCE_TYPE"

    with pytest.raises(IntegrationImportError) as missing_content:
        import_spec_for_integration(
            integration, actor=admin_user, source_type=SpecSourceType.JSON, content=""
        )
    assert missing_content.value.error_code == "MISSING_CONTENT"

    with pytest.raises(IntegrationImportError) as bad_json:
        import_spec_for_integration(
            integration,
            actor=admin_user,
            source_type=SpecSourceType.JSON,
            content="{not-valid-json",
        )
    assert bad_json.value.error_code == "SPEC_PARSE_ERROR"

    # 3. SSRF-blocked remote URL
    with pytest.raises(IntegrationImportError) as ssrf_exc:
        import_spec_for_integration(
            integration,
            actor=admin_user,
            source_type=SpecSourceType.URL,
            source_url="https://169.254.169.254/latest/meta-data/",
        )
    assert ssrf_exc.value.error_code == "SSRF_BLOCKED"


def test_import_sha256_deduplication_and_pre_activation_diff_preview():
    workspace = Organization.objects.create(name="Diff WS")
    admin_user = UserFactory.create(email="diff-admin@example.com")
    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name="Diff API",
        upstream_origin="https://api.acme-analytics.example",
    )
    spec_v1 = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    rev1, _, created1 = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=json.dumps(spec_v1),
        activate=True,
    )
    assert created1 is True

    # Re-importing identical content deduplicates by SHA-256
    rev1_dup, diff_dup, created_dup = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=json.dumps(spec_v1, indent=4),
        activate=False,
    )
    assert created_dup is False
    assert rev1_dup.id == rev1.id
    assert diff_dup.added == []
    assert diff_dup.removed == []

    # Import v2 removing POST /api/v1/reports and adding GET /api/v1/health
    spec_v2 = copy.deepcopy(spec_v1)
    del spec_v2["paths"]["/api/v1/reports"]
    spec_v2["paths"]["/api/v1/health"] = {
        "get": {"operationId": "get_health", "summary": "Health check"}
    }
    rev2, diff_v2, created2 = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=json.dumps(spec_v2),
        activate=False,
    )
    assert created2 is True
    assert rev2.id != rev1.id
    assert integration.active_spec_revision_id == rev1.id
    assert [item.operation_key for item in diff_v2.added] == ["GET /api/v1/health"]
    assert [item.operation_key for item in diff_v2.removed] == ["POST /api/v1/reports"]
    assert "POST /api/v1/reports" in diff_v2.breaking_keys


def test_spec_revision_is_immutable_after_persistence():
    workspace = Organization.objects.create(name="Immutable WS")
    admin_user = UserFactory.create(email="immutable@example.com")
    integration = ApiIntegration.objects.create(
        workspace=workspace,
        display_name="Immutable API",
        upstream_origin="https://api.acme-analytics.example",
    )
    rev, _, _ = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=FIXTURE_PATH.read_text(encoding="utf-8"),
    )

    rev.openapi_version = "3.0.0"
    with pytest.raises(ValidationError, match="immutable"):
        rev.save()

    bad_integration = ApiIntegration(
        workspace=workspace,
        display_name="Bad Origin",
        upstream_origin="ftp://bad.example.com",
    )
    with pytest.raises(ValidationError):
        bad_integration.full_clean()


def test_integrations_api_endpoints_auth_create_import_and_swagger_docs():
    workspace = Organization.objects.create(name="API WS")
    ws_admin = UserFactory.create(email="ws-admin@example.com", is_staff=True)
    ws_member = UserFactory.create(email="ws-member@example.com")
    outsider = UserFactory.create(email="outsider@example.com")

    ensure_workspace_membership(ws_admin, workspace, role=WorkspaceRole.ADMIN)
    ensure_workspace_membership(ws_member, workspace, role=WorkspaceRole.MEMBER)

    anon_client = APIClient()
    assert anon_client.get("/api/v1/integrations/").status_code == 401

    member_client = APIClient()
    member_client.force_authenticate(user=ws_member)
    create_resp_member = member_client.post(
        "/api/v1/integrations/",
        {
            "workspace_id": workspace.id,
            "display_name": "Denied",
            "upstream_origin": "https://api.acme-analytics.example",
        },
    )
    assert create_resp_member.status_code == 403

    admin_client = APIClient()
    admin_client.force_authenticate(user=ws_admin)
    create_resp = admin_client.post(
        "/api/v1/integrations/",
        {
            "workspace_id": workspace.id,
            "display_name": "Acme Analytics Prod",
            "upstream_origin": "https://api.acme-analytics.example/v1/extra",
            "auth_mode": IntegrationAuthMode.USER_BEARER,
        },
    )
    assert create_resp.status_code == 201
    integration_id = create_resp.data["data"]["id"]
    assert (
        create_resp.data["data"]["upstream_origin"]
        == "https://api.acme-analytics.example"
    )

    # Member can list workspace integrations; outsider sees empty list
    assert len(member_client.get("/api/v1/integrations/").data["data"]) == 1
    outsider_client = APIClient()
    outsider_client.force_authenticate(user=outsider)
    assert len(outsider_client.get("/api/v1/integrations/").data["data"]) == 0

    # Multipart upload import
    uploaded = SimpleUploadedFile(
        "acme-analytics.json",
        FIXTURE_PATH.read_bytes(),
        content_type="application/json",
    )
    import_resp = admin_client.post(
        f"/api/v1/integrations/{integration_id}/import-spec/",
        {"source_type": "json", "spec_file": uploaded, "activate": True},
        format="multipart",
    )
    assert import_resp.status_code == 201
    assert import_resp.data["data"]["created"] is True
    assert len(import_resp.data["data"]["diff"]["added"]) == 6

    # Confirmation endpoint
    conf_resp = member_client.post(
        "/api/v1/integrations/confirmations/",
        {
            "integration_id": integration_id,
            "operation_key": "DELETE /api/v1/reports/{report_id}",
            "arguments": {"path": {"report_id": "rpt-1"}},
            "target_summary": "Delete report rpt-1",
        },
    )
    assert conf_resp.status_code == 201
    assert conf_resp.data["data"]["status"] == "pending"

    # Swagger OpenAPI schema includes all new endpoints
    schema_resp = admin_client.get("/docs/?format=openapi")
    assert schema_resp.status_code == 200
    paths = schema_resp.json()["paths"]
    assert "/api/v1/integrations/" in paths
    assert "/api/v1/integrations/{integration_id}/import-spec/" in paths
    assert "/api/v1/integrations/{integration_id}/operations/" in paths
    assert "/api/v1/integrations/assistants/{assistant_id}/publish/" in paths
    assert "/api/v1/integrations/confirmations/" in paths
