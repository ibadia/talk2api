"""Tests for GET /api/v1/conversations/ listing, isolation, query counts, and dev seed command."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.conversations.models import (
    Conversation,
    WorkflowRevision,
    WorkflowRun,
    WorkflowRunStatus,
)
from apps.conversations.services.chat_service import create_conversation
from apps.conversations.tests.helpers import setup_demo_workspace
from apps.integrations.models import ApiIntegration, Assistant
from apps.users.factories import UserFactory
from apps.users.models import Organization, User, WorkspaceRole
from apps.users.services.workspace_service import ensure_workspace_membership


@pytest.mark.django_db
def test_list_conversations_returns_owned_conversations_ordered_by_updated_at():
    setup = setup_demo_workspace("conv-list")
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]
    wf_rev = setup["workflow_revision"]

    assert APIClient().get("/api/v1/conversations/").status_code == 401

    conv_old = create_conversation(
        workspace=ws, owner=user, assistant=assistant, title="Older Thread"
    )
    conv_new = create_conversation(
        workspace=ws, owner=user, assistant=assistant, title="Newer Thread"
    )
    now = timezone.now()
    Conversation.objects.filter(pk=conv_old.pk).update(
        updated_at=now - timedelta(hours=2)
    )
    Conversation.objects.filter(pk=conv_new.pk).update(updated_at=now)

    # Terminal run on conv_old -> active_run_status should be None
    WorkflowRun.objects.create(
        workspace=ws,
        owner=user,
        conversation=conv_old,
        workflow_revision=wf_rev,
        current_step="finish_ready",
        status=WorkflowRunStatus.COMPLETED,
    )
    # Active queued run on conv_new -> active_run_status should be "queued"
    WorkflowRun.objects.create(
        workspace=ws,
        owner=user,
        conversation=conv_new,
        workflow_revision=wf_rev,
        current_step="check_report_status",
        status=WorkflowRunStatus.QUEUED,
    )

    client = APIClient()
    client.force_authenticate(user=user)
    resp = client.get("/api/v1/conversations/")
    assert resp.status_code == 200
    items = resp.data["data"]
    assert resp.data["pagination"]["count"] == 2
    assert [it["id"] for it in items] == [conv_new.id, conv_old.id]

    first = items[0]
    assert first["title"] == "Newer Thread"
    assert first["assistant_id"] == assistant.id
    assert first["assistant_name"] == assistant.name
    assert first["workspace_id"] == ws.id
    assert first["status"] == "active"
    assert first["updated_at"] is not None
    assert first["active_run_status"] == "queued"

    second = items[1]
    assert second["active_run_status"] is None


@pytest.mark.django_db
def test_list_conversations_enforces_workspace_and_owner_isolation_and_filters():
    setup = setup_demo_workspace("conv-iso")
    ws_a = setup["workspace"]
    owner_a = setup["user"]
    assistant_a = setup["assistant"]

    peer_a = UserFactory.create(email="conv-peer@example.com")
    ensure_workspace_membership(peer_a, ws_a, role=WorkspaceRole.MEMBER)

    ws_b = Organization.objects.create(name="Other WS")
    user_b = UserFactory.create(email="conv-other@example.com")
    ensure_workspace_membership(user_b, ws_b, role=WorkspaceRole.MEMBER)

    create_conversation(
        workspace=ws_a, owner=owner_a, assistant=assistant_a, title="Owner Secret"
    )
    peer_conv = create_conversation(
        workspace=ws_a, owner=peer_a, assistant=assistant_a, title="Peer Thread"
    )

    peer_client = APIClient()
    peer_client.force_authenticate(user=peer_a)
    peer_resp = peer_client.get(
        f"/api/v1/conversations/?workspace_id={ws_a.id}&assistant_id={assistant_a.id}"
    )
    assert peer_resp.status_code == 200
    assert [c["id"] for c in peer_resp.data["data"]] == [peer_conv.id]

    # Filtering by another assistant returns empty list
    empty_resp = peer_client.get("/api/v1/conversations/?assistant_id=999999")
    assert empty_resp.status_code == 200
    assert empty_resp.data["data"] == []

    # Outsider cannot see WS A conversations or query WS A
    client_b = APIClient()
    client_b.force_authenticate(user=user_b)
    assert client_b.get("/api/v1/conversations/").data["data"] == []
    assert (
        client_b.get(f"/api/v1/conversations/?workspace_id={ws_a.id}").status_code
        == 403
    )


@pytest.mark.django_db
def test_list_conversations_query_count_is_constant_no_n_plus_1(
    django_assert_num_queries,
):
    setup = setup_demo_workspace("conv-qc")
    ws = setup["workspace"]
    user = setup["user"]
    assistant = setup["assistant"]
    wf_rev = setup["workflow_revision"]

    client = APIClient()
    client.force_authenticate(user=user)

    for i in range(2):
        conv = create_conversation(
            workspace=ws, owner=user, assistant=assistant, title=f"Thread {i}"
        )
        WorkflowRun.objects.create(
            workspace=ws,
            owner=user,
            conversation=conv,
            workflow_revision=wf_rev,
            current_step="select_campaign",
            status=WorkflowRunStatus.WAITING_INPUT,
        )

    with django_assert_num_queries(3):
        resp_small = client.get("/api/v1/conversations/")
    assert resp_small.status_code == 200
    assert len(resp_small.data["data"]) == 2

    for i in range(2, 10):
        conv = create_conversation(
            workspace=ws, owner=user, assistant=assistant, title=f"Thread {i}"
        )
        WorkflowRun.objects.create(
            workspace=ws,
            owner=user,
            conversation=conv,
            workflow_revision=wf_rev,
            current_step="select_campaign",
            status=WorkflowRunStatus.WAITING_INPUT,
        )

    with django_assert_num_queries(3):
        resp_large = client.get("/api/v1/conversations/")
    assert resp_large.status_code == 200
    assert len(resp_large.data["data"]) == 10


@pytest.mark.django_db
def test_seed_dev_workspace_command_is_idempotent():
    call_command("seed_dev_workspace")
    call_command("seed_dev_workspace")

    admin_user = User.objects.get(email="admin@chatbotify.local")
    assert admin_user.is_superuser is True
    assert admin_user.is_staff is True
    assert admin_user.check_password("admin123") is True

    ws = Organization.objects.get(name="Demo Workspace")
    assert ApiIntegration.objects.filter(workspace=ws).count() == 1
    assert Assistant.objects.filter(workspace=ws).count() == 1
    assert (
        WorkflowRevision.objects.filter(
            workspace=ws, workflow_key="demo_create_report_v1", is_published=True
        ).count()
        == 1
    )
