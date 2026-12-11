"""Tests for publishing assistant workflows via POST /api/v1/assistants/{id}/workflows/."""

from __future__ import annotations

import copy

import pytest
from rest_framework.test import APIClient

from apps.conversations.models import WorkflowRevision
from apps.conversations.tests.helpers import (
    load_workflow_fixture,
    setup_demo_workspace,
)
from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership


@pytest.mark.django_db
def test_publish_workflow_creates_versioned_revision_and_increments_version():
    setup = setup_demo_workspace("wf-pub-v", include_workflow=False)
    assistant = setup["assistant"]
    admin = setup["user"]

    client = APIClient()
    client.force_authenticate(user=admin)

    wf_def = load_workflow_fixture()
    first = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": wf_def},
        format="json",
    )
    assert first.status_code == 201
    assert first.data["data"]["workflow_key"] == "demo_create_report_v1"
    assert first.data["data"]["version_number"] == 1
    assert first.data["data"]["is_published"] is True

    wf_v2 = copy.deepcopy(wf_def)
    wf_v2["title"] = "Acme Analytics Report Creation v2"
    second = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": wf_v2},
        format="json",
    )
    assert second.status_code == 201
    assert second.data["data"]["version_number"] == 2
    assert (
        second.data["data"]["definition"]["title"]
        == "Acme Analytics Report Creation v2"
    )
    assert WorkflowRevision.objects.filter(assistant=assistant).count() == 2


@pytest.mark.django_db
def test_publish_workflow_accepts_raw_workflow_json_body():
    setup = setup_demo_workspace("wf-pub-raw", include_workflow=False)
    assistant = setup["assistant"]
    admin = setup["user"]

    client = APIClient()
    client.force_authenticate(user=admin)

    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        load_workflow_fixture(),
        format="json",
    )
    assert resp.status_code == 201
    assert resp.data["data"]["workflow_key"] == "demo_create_report_v1"
    assert resp.data["data"]["version_number"] == 1


@pytest.mark.django_db
def test_publish_workflow_returns_400_with_structured_errors_on_validation_failure():
    setup = setup_demo_workspace("wf-pub-err", include_workflow=False)
    assistant = setup["assistant"]
    admin = setup["user"]

    bad_def = copy.deepcopy(load_workflow_fixture())
    bad_def["start_step"] = "nonexistent_step"

    client = APIClient()
    client.force_authenticate(user=admin)
    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": bad_def},
        format="json",
    )
    assert resp.status_code == 400
    assert resp.data["error"]["code"] == "WORKFLOW_VALIDATION_ERROR"
    assert isinstance(resp.data["error"]["errors"], list)
    assert len(resp.data["error"]["errors"]) >= 1
    assert WorkflowRevision.objects.filter(assistant=assistant).count() == 0


@pytest.mark.django_db
def test_publish_workflow_rejects_non_admin_member_with_403():
    setup = setup_demo_workspace("wf-pub-403", include_workflow=False)
    assistant = setup["assistant"]

    # Member of target workspace only -> blocked at view-level IsWorkspaceAdmin
    member = UserFactory.create(email="wf-member-only@example.com")
    ensure_workspace_membership(member, setup["workspace"], role=WorkspaceRole.MEMBER)

    client = APIClient()
    client.force_authenticate(user=member)
    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": load_workflow_fixture()},
        format="json",
    )
    assert resp.status_code == 403

    # Admin of another workspace but plain MEMBER of target workspace -> blocked at object-level
    other_ws = Organization.objects.create(name="Other Admin WS")
    ensure_workspace_membership(member, other_ws, role=WorkspaceRole.ADMIN)
    resp_obj = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": load_workflow_fixture()},
        format="json",
    )
    assert resp_obj.status_code == 403


@pytest.mark.django_db
def test_publish_workflow_returns_404_for_cross_workspace_admin():
    setup = setup_demo_workspace("wf-pub-404", include_workflow=False)
    assistant = setup["assistant"]

    other_ws = Organization.objects.create(name="Cross WS")
    other_admin = UserFactory.create(email="wf-cross-admin@example.com")
    ensure_workspace_membership(other_admin, other_ws, role=WorkspaceRole.OWNER)

    client = APIClient()
    client.force_authenticate(user=other_admin)
    resp = client.post(
        f"/api/v1/assistants/{assistant.id}/workflows/",
        {"definition": load_workflow_fixture()},
        format="json",
    )
    assert resp.status_code == 404
