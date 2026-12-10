from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from rest_framework.test import APIClient

from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AttemptStatus,
    ImportedOperation,
    OperationActionPolicy,
    OperationExposureMode,
    OperationGrant,
    SpecSourceType,
)
from apps.integrations.services.executor_service import (
    ExecutionContext,
    execute_operation,
)
from apps.integrations.services.import_service import import_spec_for_integration
from apps.integrations.services.publish_service import (
    CrossWorkspacePublicationError,
    GrantSpec,
    IncompatiblePublishError,
    publish_assistant_revision,
    revoke_operation_grant,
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


def _setup_workspace_with_spec(name: str, email: str):
    ws = Organization.objects.create(name=name)
    user = UserFactory.create(email=email)
    ensure_workspace_membership(user, ws, role=WorkspaceRole.ADMIN)
    integration = ApiIntegration.objects.create(
        workspace=ws,
        display_name=f"{name} API",
        upstream_origin="https://api.acme-analytics.example",
    )
    rev, _, _ = import_spec_for_integration(
        integration,
        actor=user,
        source_type=SpecSourceType.JSON,
        content=FIXTURE_PATH.read_text(encoding="utf-8"),
        activate=True,
    )
    ops_by_name = {
        op.public_name: op for op in ImportedOperation.objects.filter(revision=rev)
    }
    assistant = Assistant.objects.create(workspace=ws, name=f"{name} Bot")
    return ws, user, integration, rev, ops_by_name, assistant


def test_atomic_publish_creates_revision_grants_and_flips_active_revision():
    ws, admin_user, _integration, _rev, ops, assistant = _setup_workspace_with_spec(
        "Publish WS", "pub-admin@example.com"
    )

    rev1 = publish_assistant_revision(
        assistant,
        actor=admin_user,
        system_prompt="You are a Acme Analytics assistant.",
        model_settings={"temperature": 0.1},
        grant_specs=[
            GrantSpec(
                imported_operation_id=ops["list_campaigns"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.READ,
            ),
            GrantSpec(
                imported_operation_id=ops["delete_report"].id,
                exposure_mode=OperationExposureMode.DIRECT,
                action_policy=OperationActionPolicy.DESTRUCTIVE,
                require_confirmation=False,  # Forced True for DESTRUCTIVE
            ),
        ],
    )
    assistant.refresh_from_db()
    assert rev1.version_number == 1
    assert rev1.is_published is True
    assert assistant.active_revision_id == rev1.id

    delete_grant = OperationGrant.objects.get(
        assistant_revision=rev1,
        imported_operation=ops["delete_report"],
    )
    assert delete_grant.require_confirmation is True
    assert delete_grant.effective_require_confirmation is True

    # Publish v2 via REST API
    client = APIClient()
    client.force_authenticate(user=admin_user)
    resp = client.post(
        f"/api/v1/integrations/assistants/{assistant.id}/publish/",
        {
            "system_prompt": "Updated prompt v2",
            "model_settings": {"temperature": 0.2},
            "grants": [
                {
                    "imported_operation_id": ops["list_campaigns"].id,
                    "exposure_mode": "direct",
                    "action_policy": "read",
                },
                {
                    "imported_operation_id": ops["create_report"].id,
                    "exposure_mode": "workflow_only",
                    "action_policy": "write",
                },
            ],
            "workflow_operation_keys": ["POST /api/v1/reports"],
        },
    )
    assert resp.status_code == 201
    assert resp.data["data"]["version_number"] == 2
    assert len(resp.data["data"]["grants"]) == 2
    assistant.refresh_from_db()
    assert assistant.active_revision_id == resp.data["data"]["id"]


def test_cross_workspace_operation_grant_is_blocked():
    _ws_a, admin_a, _int_a, _rev_a, _ops_a, assistant_a = _setup_workspace_with_spec(
        "WS A", "admin-a@example.com"
    )
    _ws_b, _admin_b, _int_b, _rev_b, ops_b, _assistant_b = _setup_workspace_with_spec(
        "WS B", "admin-b@example.com"
    )

    with pytest.raises(CrossWorkspacePublicationError) as exc_info:
        publish_assistant_revision(
            assistant_a,
            actor=admin_a,
            grant_specs=[
                GrantSpec(imported_operation_id=ops_b["list_campaigns"].id),
            ],
        )
    assert exc_info.value.error_code == "CROSS_WORKSPACE_GRANT"
    assistant_a.refresh_from_db()
    assert assistant_a.active_revision_id is None

    # Also verify REST API returns 403
    client = APIClient()
    client.force_authenticate(user=admin_a)
    resp = client.post(
        f"/api/v1/integrations/assistants/{assistant_a.id}/publish/",
        {
            "grants": [
                {"imported_operation_id": ops_b["list_campaigns"].id},
            ],
        },
    )
    assert resp.status_code == 403
    assert resp.data["error"]["code"] == "CROSS_WORKSPACE_GRANT"


def test_unsupported_and_stale_revision_operations_are_rejected():
    _ws, admin_user, integration, _rev1, ops1, assistant = _setup_workspace_with_spec(
        "Unsupported WS", "unsup-admin@example.com"
    )

    # Enabling UNSUPPORTED upload_asset must be blocked
    with pytest.raises(IncompatiblePublishError) as unsup_exc:
        publish_assistant_revision(
            assistant,
            actor=admin_user,
            grant_specs=[
                GrantSpec(
                    imported_operation_id=ops1["upload_asset"].id,
                    is_enabled=True,
                )
            ],
        )
    assert "POST /api/v1/uploads" in unsup_exc.value.details["unsupported_operations"]

    # Activate a newer revision so ops1 become stale
    spec_v2 = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    spec_v2["info"]["version"] = "2.0.0"
    import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=json.dumps(spec_v2),
        activate=True,
    )

    with pytest.raises(IncompatiblePublishError) as stale_exc:
        publish_assistant_revision(
            assistant,
            actor=admin_user,
            grant_specs=[
                GrantSpec(imported_operation_id=ops1["list_campaigns"].id),
            ],
        )
    assert (
        "GET /api/v1/campaigns"
        in stale_exc.value.details["inactive_revision_operations"]
    )
    assistant.refresh_from_db()
    assert assistant.active_revision_id is None


def test_breaking_or_deleted_operation_blocks_publish():
    _ws, admin_user, integration, _rev1, ops1, assistant = _setup_workspace_with_spec(
        "Breaking WS", "break-admin@example.com"
    )

    rev1 = publish_assistant_revision(
        assistant,
        actor=admin_user,
        grant_specs=[
            GrantSpec(imported_operation_id=ops1["list_campaigns"].id),
            GrantSpec(imported_operation_id=ops1["create_report"].id),
        ],
    )
    assert rev1.version_number == 1

    # Upload and activate v2 spec deleting create_report
    spec_v2 = copy.deepcopy(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))
    del spec_v2["paths"]["/api/v1/reports"]
    rev_spec_v2, _, _ = import_spec_for_integration(
        integration,
        actor=admin_user,
        source_type=SpecSourceType.JSON,
        content=json.dumps(spec_v2),
        activate=True,
    )
    ops2 = {
        op.public_name: op
        for op in ImportedOperation.objects.filter(revision=rev_spec_v2)
    }

    # Blocked when workflow still references deleted operation
    with pytest.raises(IncompatiblePublishError) as wf_exc:
        publish_assistant_revision(
            assistant,
            actor=admin_user,
            grant_specs=[GrantSpec(imported_operation_id=ops2["list_campaigns"].id)],
            workflow_operation_keys=["POST /api/v1/reports"],
        )
    assert "POST /api/v1/reports" in wf_exc.value.details["missing_workflow_operations"]

    # Blocked even without workflow_operation_keys because previously granted op was deleted in v2
    with pytest.raises(IncompatiblePublishError) as brk_exc:
        publish_assistant_revision(
            assistant,
            actor=admin_user,
            grant_specs=[GrantSpec(imported_operation_id=ops2["list_campaigns"].id)],
        )
    assert any(
        item["operation_key"] == "POST /api/v1/reports"
        for item in brk_exc.value.details["breaking_operations"]
    )

    # REST API also returns 400 with structured details
    client = APIClient()
    client.force_authenticate(user=admin_user)
    resp = client.post(
        f"/api/v1/integrations/assistants/{assistant.id}/publish/",
        {
            "grants": [{"imported_operation_id": ops2["list_campaigns"].id}],
            "workflow_operation_keys": ["POST /api/v1/reports"],
        },
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "INCOMPATIBLE_PUBLISH"


def test_revoke_operation_grant_disables_grant_immediately():
    ws, admin_user, _integration, _rev, ops, assistant = _setup_workspace_with_spec(
        "Revoke WS", "revoke-admin@example.com"
    )
    rev1 = publish_assistant_revision(
        assistant,
        actor=admin_user,
        grant_specs=[GrantSpec(imported_operation_id=ops["list_campaigns"].id)],
    )
    grant = OperationGrant.objects.get(
        assistant_revision=rev1,
        imported_operation=ops["list_campaigns"],
    )
    assert grant.is_enabled is True

    revoke_operation_grant(grant)
    grant.refresh_from_db()
    assert grant.is_enabled is False

    result = execute_operation(
        ExecutionContext(
            workspace_id=ws.id,
            actor=admin_user,
            assistant=assistant,
            caller_context="workflow_runner",
            upstream_bearer_token="tok-123",
        ),
        operation_key_or_id="GET /api/v1/campaigns",
        arguments={},
    )
    assert result.ok is False
    assert result.status == AttemptStatus.DENIED
    assert result.error_code == "OPERATION_GRANT_REVOKED"
