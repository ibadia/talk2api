from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from django.contrib.admin.sites import AdminSite
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from rest_framework.test import APIClient

from apps.integrations.admin import (
    ApiIntegrationAdmin,
    ApiIntegrationAdminForm,
    AssistantAdmin,
    AssistantRevisionAdmin,
    ImportedOperationAdmin,
    ImportedOperationInline,
    OperationAttemptAdmin,
    OperationConfirmationAdmin,
    OperationGrantAdmin,
    SpecRevisionAdmin,
)
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AssistantRevision,
    AttemptStatus,
    ImportedOperation,
    OperationAttempt,
    OperationConfirmation,
    OperationGrant,
    SpecRevision,
    SpecSourceType,
)
from apps.integrations.services.confirmation_service import create_confirmation
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    GrantSpec,
    publish_assistant_revision,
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


def _admin_request(user, path="/admin/"):
    req = RequestFactory().get(path)
    req.user = user
    req.session = {}
    req._messages = FallbackStorage(req)
    return req


def _seed_workspace_stack(name: str, email: str):
    ws = Organization.objects.create(name=name)
    staff_user = UserFactory.create(email=email, is_staff=True)
    ensure_workspace_membership(staff_user, ws, role=WorkspaceRole.ADMIN)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name=f"{name} Integration",
        upstream_origin="https://api.acme-analytics.example",
    )
    rev, _, _ = import_spec_for_integration(
        integration,
        actor=staff_user,
        source_type=SpecSourceType.JSON,
        content=FIXTURE_PATH.read_text(encoding="utf-8"),
        activate=True,
    )
    op = ImportedOperation.objects.filter(
        revision=rev, public_name="list_campaigns"
    ).first()
    assistant = Assistant.objects.create(workspace=ws, name=f"{name} Bot")
    asst_rev = publish_assistant_revision(
        assistant,
        actor=staff_user,
        grant_specs=[GrantSpec(imported_operation_id=op.id)],
    )
    grant = OperationGrant.objects.get(assistant_revision=asst_rev)
    conf = create_confirmation(
        workspace=ws,
        actor=staff_user,
        integration=integration,
        operation_key=op.operation_key,
        arguments={},
        target_summary="Confirm op",
    )
    attempt = OperationAttempt.objects.create(
        workspace=ws,
        actor=staff_user,
        integration=integration,
        imported_operation=op,
        operation_key=op.operation_key,
        arguments_digest="abc",
        status=AttemptStatus.SUCCEEDED,
        http_status=200,
        trace_id=f"trace-{ws.id}",
    )
    return SimpleNamespace(
        ws=ws,
        user=staff_user,
        integration=integration,
        rev=rev,
        op=op,
        assistant=assistant,
        asst_rev=asst_rev,
        grant=grant,
        conf=conf,
        attempt=attempt,
    )


def test_admin_querysets_are_scoped_to_user_workspaces():
    a = _seed_workspace_stack("Admin WS A", "staff-a@example.com")
    b = _seed_workspace_stack("Admin WS B", "staff-b@example.com")
    superuser = UserFactory.create(
        email="super-admin@example.com", is_staff=True, is_superuser=True
    )

    site = AdminSite()
    req_a = _admin_request(a.user)
    req_super = _admin_request(superuser)

    admin_checks = [
        (ApiIntegrationAdmin(ApiIntegration, site), a.integration, b.integration),
        (SpecRevisionAdmin(SpecRevision, site), a.rev, b.rev),
        (ImportedOperationAdmin(ImportedOperation, site), a.op, b.op),
        (AssistantAdmin(Assistant, site), a.assistant, b.assistant),
        (AssistantRevisionAdmin(AssistantRevision, site), a.asst_rev, b.asst_rev),
        (OperationGrantAdmin(OperationGrant, site), a.grant, b.grant),
        (OperationConfirmationAdmin(OperationConfirmation, site), a.conf, b.conf),
        (OperationAttemptAdmin(OperationAttempt, site), a.attempt, b.attempt),
    ]

    for model_admin, obj_a, obj_b in admin_checks:
        qs_a = set(model_admin.get_queryset(req_a).values_list("pk", flat=True))
        assert obj_a.pk in qs_a
        assert obj_b.pk not in qs_a

        qs_super = set(model_admin.get_queryset(req_super).values_list("pk", flat=True))
        assert {obj_a.pk, obj_b.pk}.issubset(qs_super)


def test_admin_foreignkey_formfields_are_scoped_to_user_workspaces():
    a = _seed_workspace_stack("FK WS A", "fk-a@example.com")
    b = _seed_workspace_stack("FK WS B", "fk-b@example.com")

    site = AdminSite()
    req_a = _admin_request(a.user)

    int_admin = ApiIntegrationAdmin(ApiIntegration, site)
    ws_field = int_admin.formfield_for_foreignkey(
        ApiIntegration._meta.get_field("workspace"), req_a
    )
    assert list(ws_field.queryset.values_list("pk", flat=True)) == [a.ws.pk]

    rev_field = int_admin.formfield_for_foreignkey(
        ApiIntegration._meta.get_field("active_spec_revision"), req_a
    )
    assert list(rev_field.queryset.values_list("pk", flat=True)) == [a.rev.pk]

    grant_admin = OperationGrantAdmin(OperationGrant, site)
    op_field = grant_admin.formfield_for_foreignkey(
        OperationGrant._meta.get_field("imported_operation"), req_a
    )
    op_ids = set(op_field.queryset.values_list("pk", flat=True))
    assert a.op.pk in op_ids
    assert b.op.pk not in op_ids


def test_imported_operation_admin_renders_side_by_side_schema_and_http_panel():
    a = _seed_workspace_stack("Panel WS", "panel@example.com")
    site = AdminSite()

    op_admin = ImportedOperationAdmin(ImportedOperation, site)
    panel_html = op_admin.schema_and_http_panel(a.op)
    assert "Model-facing Argument Schema" in panel_html
    assert "Private Outbound HTTP Method &amp; Path" in panel_html
    assert "/api/v1/campaigns" in panel_html
    assert "GET" in panel_html

    inline = ImportedOperationInline(SpecRevision, site)
    inline_html = inline.schema_and_http_panel(a.op)
    assert "Model-facing Argument Schema" in inline_html
    assert inline.has_add_permission(_admin_request(a.user)) is False

    # Verify ApiIntegrationAdmin save_model imports uploaded spec and renders diff preview
    int_admin = ApiIntegrationAdmin(ApiIntegration, site)
    req = _admin_request(a.user)
    form = ApiIntegrationAdminForm(
        data={
            "workspace": a.ws.pk,
            "display_name": "Admin Upload Integration",
            "upstream_origin": "https://api.acme-analytics.example",
            "auth_mode": "user_bearer",
            "import_metadata": "{}",
            "spec_source_type": "json",
            "activate_imported_spec": True,
        },
        files={
            "spec_file": SimpleUploadedFile(
                "spec.json", FIXTURE_PATH.read_bytes(), content_type="application/json"
            )
        },
    )
    assert form.is_valid(), form.errors
    obj = form.save(commit=False)
    int_admin.save_model(req, obj, form, change=False)
    obj.refresh_from_db()
    assert obj.active_spec_revision_id is not None
    diff_html = int_admin.last_import_diff_preview(obj)
    assert "Added:" in diff_html


def test_operation_attempt_and_spec_revision_admin_permissions():
    a = _seed_workspace_stack("ReadOnly WS", "ro@example.com")
    site = AdminSite()
    req = _admin_request(a.user)

    attempt_admin = OperationAttemptAdmin(OperationAttempt, site)
    assert attempt_admin.has_add_permission(req) is False
    assert attempt_admin.has_change_permission(req, a.attempt) is False
    assert attempt_admin.has_delete_permission(req, a.attempt) is False

    spec_admin = SpecRevisionAdmin(SpecRevision, site)
    assert spec_admin.has_change_permission(req, a.rev) is False


def _build_synthetic_spec(op_count: int) -> str:
    paths = {}
    for idx in range(op_count):
        paths[f"/api/v1/items/{idx}"] = {
            "get": {
                "operationId": f"get_item_{idx}",
                "summary": f"Fetch item {idx}",
            }
        }
    return json.dumps(
        {
            "openapi": "3.1.0",
            "info": {"title": f"Perf Spec {op_count}", "version": "1.0.0"},
            "paths": paths,
        }
    )


def test_operations_list_api_executes_constant_sql_queries_for_5_vs_50_ops(
    django_assert_num_queries,
):
    ws = Organization.objects.create(name="Perf WS")
    member = UserFactory.create(email="perf-member@example.com")
    ensure_workspace_membership(member, ws, role=WorkspaceRole.MEMBER)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name="Perf API",
        upstream_origin="https://api.acme-analytics.example",
    )

    import_spec_for_integration(
        integration,
        actor=member,
        source_type=SpecSourceType.JSON,
        content=_build_synthetic_spec(5),
        activate=True,
    )

    client = APIClient()
    client.force_authenticate(user=member)

    with django_assert_num_queries(4):
        resp_5 = client.get(f"/api/v1/integrations/{integration.id}/operations/")
    assert resp_5.status_code == 200
    assert resp_5.data["pagination"]["count"] == 5
    assert len(resp_5.data["data"]) == 5

    # Upgrade active revision to 50 operations and verify identical constant SQL query count
    import_spec_for_integration(
        integration,
        actor=member,
        source_type=SpecSourceType.JSON,
        content=_build_synthetic_spec(50),
        activate=True,
    )

    with django_assert_num_queries(4):
        resp_50 = client.get(
            f"/api/v1/integrations/{integration.id}/operations/?limit=50"
        )
    assert resp_50.status_code == 200
    assert resp_50.data["pagination"]["count"] == 50
    assert len(resp_50.data["data"]) == 50
