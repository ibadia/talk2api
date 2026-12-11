"""Constant query-count regression tests protecting integration/workflow list views from N+1 queries."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.conversations.models import WorkflowRevision
from apps.conversations.tests.helpers import setup_demo_workspace
from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    ImportedOperation,
    OperationSupportStatus,
)
from apps.integrations.services.integration_service import (
    IntegrationServiceError,
    create_integration_for_workspace,
    list_operations_for_integration,
)


@pytest.mark.django_db
def test_assistants_list_query_count_is_constant_for_2_vs_12_assistants():
    setup = setup_demo_workspace("qcount-assistants")
    ws = setup["workspace"]
    user = setup["user"]

    Assistant.objects.create(workspace=ws, name="Assistant 2")
    client = APIClient()
    client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx_small:
        resp_small = client.get("/api/v1/integrations/assistants/?limit=20")
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]) == 2

    Assistant.objects.bulk_create(
        [Assistant(workspace=ws, name=f"Assistant {idx}") for idx in range(3, 13)]
    )
    with CaptureQueriesContext(connection) as ctx_large:
        resp_large = client.get("/api/v1/integrations/assistants/?limit=20")
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == 12

    assert len(ctx_small) == len(ctx_large)
    assert len(ctx_large) <= 7


@pytest.mark.django_db
def test_integration_operations_list_query_count_is_constant_for_4_vs_16_ops():
    setup = setup_demo_workspace("qcount-ops")
    integration = setup["integration"]
    spec_rev = integration.active_spec_revision
    user = setup["user"]

    client = APIClient()
    client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx_small:
        resp_small = client.get(
            f"/api/v1/integrations/{integration.id}/operations/?limit=25"
        )
    assert resp_small.status_code == 200
    initial_count = len(resp_small.data["data"])
    assert initial_count >= 1

    ImportedOperation.objects.bulk_create(
        [
            ImportedOperation(
                revision=spec_rev,
                operation_key=f"GET /api/v1/extra-{idx}",
                public_name=f"get_extra_{idx}",
                summary=f"Extra op {idx}",
                argument_schema={"type": "object", "properties": {}},
                private_http_mapping={
                    "method": "GET",
                    "path_template": f"/api/v1/extra-{idx}",
                },
                support_status=OperationSupportStatus.SUPPORTED,
            )
            for idx in range(12)
        ]
    )

    with CaptureQueriesContext(connection) as ctx_large:
        resp_large = client.get(
            f"/api/v1/integrations/{integration.id}/operations/?limit=25"
        )
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == initial_count + 12

    assert len(ctx_small) == len(ctx_large)
    assert len(ctx_large) <= 6


@pytest.mark.django_db
def test_assistant_workflows_list_query_count_is_constant_for_1_vs_11_workflows():
    setup = setup_demo_workspace("qcount-wf-list")
    ws = setup["workspace"]
    assistant = setup["assistant"]
    user = setup["user"]

    client = APIClient()
    client.force_authenticate(user=user)

    with CaptureQueriesContext(connection) as ctx_small:
        resp_small = client.get(
            f"/api/v1/assistants/{assistant.id}/workflows/?limit=20"
        )
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]) == 1

    WorkflowRevision.objects.bulk_create(
        [
            WorkflowRevision(
                workspace=ws,
                assistant=assistant,
                workflow_key=f"wf_extra_{idx}",
                format_version="1.0",
                version_number=1,
                definition={
                    "format_version": "1.0",
                    "workflow_key": f"wf_extra_{idx}",
                    "start_step": "done",
                    "steps": {"done": {"kind": "finish"}},
                },
                referenced_operation_keys=[],
                is_published=True,
                published_by=user,
            )
            for idx in range(10)
        ]
    )

    with CaptureQueriesContext(connection) as ctx_large:
        resp_large = client.get(
            f"/api/v1/assistants/{assistant.id}/workflows/?limit=20"
        )
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == 11

    assert len(ctx_small) == len(ctx_large)
    assert len(ctx_large) <= 6


@pytest.mark.django_db
def test_integration_service_handles_missing_workspace_and_empty_spec_revision():
    with pytest.raises(IntegrationServiceError) as exc_info:
        create_integration_for_workspace(
            workspace_id=999999,
            display_name="Missing WS",
            upstream_origin="https://api.example.com",
            auth_mode="none",
        )
    assert exc_info.value.status_code == 404

    setup = setup_demo_workspace("empty-spec-rev")
    integration = ApiIntegration.objects.create(
        workspace=setup["workspace"],
        display_name="No Spec Yet",
        upstream_origin="https://nospec.example.com",
    )
    assert list(list_operations_for_integration(integration)) == []
