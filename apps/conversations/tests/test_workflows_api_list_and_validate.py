"""Tests for listing and dry-run validating assistant workflows via REST API."""

from __future__ import annotations

import copy

import pytest
from rest_framework.test import APIClient

from apps.conversations.tests.helpers import (
    load_workflow_fixture,
    setup_demo_workspace,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership


@pytest.mark.django_db
def test_list_assistant_workflows_returns_published_revisions_and_blocks_anonymous():
    setup = setup_demo_workspace("wf-list")
    assistant = setup["assistant"]
    user = setup["user"]

    anon = APIClient()
    assert anon.get(f"/api/v1/assistants/{assistant.id}/workflows/").status_code == 401

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.get(f"/api/v1/assistants/{assistant.id}/workflows/")
    assert resp.status_code == 200
    assert resp.data["pagination"]["count"] == 1
    items = resp.data["data"]
    assert len(items) == 1
    wf = items[0]
    assert wf["workflow_key"] == "demo_create_report_v1"
    assert wf["version_number"] == 1
    assert wf["format_version"] == "1.0"
    assert wf["is_published"] is True
    assert wf["published_at"] is not None
    assert "GET /api/v1/campaigns" in wf["referenced_operation_keys"]
    assert wf["definition"]["workflow_key"] == "demo_create_report_v1"


@pytest.mark.django_db
def test_list_and_validate_workflows_enforce_cross_workspace_404():
    setup = setup_demo_workspace("wf-iso-a")
    assistant = setup["assistant"]

    other_ws = Organization.objects.create(name="Outsider WS")
    outsider = UserFactory.create(email="wf-outsider@example.com")
    ensure_workspace_membership(outsider, other_ws, role=WorkspaceRole.OWNER)

    client = APIClient()
    client.force_authenticate(user=outsider)

    list_resp = client.get(f"/api/v1/assistants/{assistant.id}/workflows/")
    assert list_resp.status_code == 404

    val_resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/validate/",
        {"definition": load_workflow_fixture()},
        format="json",
    )
    assert val_resp.status_code == 404


@pytest.mark.django_db
def test_validate_workflow_endpoint_returns_valid_summary_for_valid_definition():
    setup = setup_demo_workspace("wf-val-ok", include_workflow=False)
    assistant = setup["assistant"]

    member = UserFactory.create(email="wf-member-val@example.com")
    ensure_workspace_membership(member, setup["workspace"], role=WorkspaceRole.MEMBER)

    client = APIClient()
    client.force_authenticate(user=member)

    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/validate/",
        {"definition": load_workflow_fixture()},
        format="json",
    )
    assert resp.status_code == 200
    payload = resp.data["data"]
    assert payload["valid"] is True
    assert payload["workflow_key"] == "demo_create_report_v1"
    assert "POST /api/v1/reports" in payload["referenced_operation_keys"]
    assert payload["errors"] == []


@pytest.mark.django_db
def test_validate_workflow_endpoint_returns_structured_errors_for_invalid_definition():
    setup = setup_demo_workspace("wf-val-bad", include_workflow=False)
    assistant = setup["assistant"]
    user = setup["user"]

    bad_def = copy.deepcopy(load_workflow_fixture())
    bad_def["steps"]["list_campaigns"]["operation_key"] = "GET /api/v1/ungranted"

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/validate/",
        {"definition": bad_def},
        format="json",
    )
    assert resp.status_code == 200
    payload = resp.data["data"]
    assert payload["valid"] is False
    assert len(payload["errors"]) >= 1
    first_err = payload["errors"][0]
    assert "code" in first_err
    assert "path" in first_err
    assert "message" in first_err
