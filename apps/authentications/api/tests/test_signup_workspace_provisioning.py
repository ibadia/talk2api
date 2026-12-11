"""Tests for automatic personal OWNER workspace provisioning on POST /auth/signup/."""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.users.models import Organization, User, WorkspaceMembership, WorkspaceRole
from apps.users.services.workspace_service import provision_default_workspace_for_user


@pytest.mark.django_db
def test_signup_auto_provisions_owner_workspace_and_enables_api_access():
    client = APIClient()
    signup_resp = client.post(
        "/auth/signup/",
        {
            "email": "newfounder@example.com",
            "password": "StrongPassword123!",
            "confirm_password": "StrongPassword123!",
        },
        format="json",
    )
    assert signup_resp.status_code == 201
    data = signup_resp.data["data"]
    assert data["user"]["email"] == "newfounder@example.com"
    access_token = data["token"]["access"]
    workspace_id = data["workspace_id"]
    assert workspace_id is not None

    user = User.objects.get(email="newfounder@example.com")
    assert user.organization_id == workspace_id
    membership = WorkspaceMembership.objects.get(
        user=user,
        organization_id=workspace_id,
    )
    assert membership.role == WorkspaceRole.OWNER

    authed_client = APIClient()
    authed_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

    # Can immediately access integrations list
    list_resp = authed_client.get("/api/v1/integrations/")
    assert list_resp.status_code == 200
    assert list_resp.data["data"] == []

    # Can immediately create an API integration in their provisioned workspace
    integ_resp = authed_client.post(
        "/api/v1/integrations/",
        {
            "workspace_id": workspace_id,
            "display_name": "My First API",
            "upstream_origin": "https://api.example.com",
            "auth_mode": "user_bearer",
        },
        format="json",
    )
    assert integ_resp.status_code == 201
    assert integ_resp.data["data"]["workspace_id"] == workspace_id

    # Can immediately create an Assistant in their provisioned workspace
    asst_resp = authed_client.post(
        "/api/v1/integrations/assistants/",
        {
            "workspace_id": workspace_id,
            "name": "My First Assistant",
            "description": "Created right after signup",
        },
        format="json",
    )
    assert asst_resp.status_code == 201
    assert asst_resp.data["data"]["workspace_id"] == workspace_id


@pytest.mark.django_db
def test_provision_default_workspace_for_user_is_idempotent():
    user = User.objects.create_user(
        email="idempotent-ws@example.com",
        password="StrongPassword123!",
        name="Idempotent User",
    )
    ws_first = provision_default_workspace_for_user(user)
    ws_second = provision_default_workspace_for_user(user)

    assert ws_first.id == ws_second.id
    assert ws_first.name == "idempotent-ws@example.com's Workspace"
    assert (
        WorkspaceMembership.objects.filter(user=user, organization=ws_first).count()
        == 1
    )
    assert (
        WorkspaceMembership.objects.get(user=user, organization=ws_first).role
        == WorkspaceRole.OWNER
    )


@pytest.mark.django_db
def test_signup_validation_error_does_not_create_workspace():
    initial_org_count = Organization.objects.count()
    client = APIClient()
    resp = client.post(
        "/auth/signup/",
        {
            "email": "mismatch@example.com",
            "password": "StrongPassword123!",
            "confirm_password": "DifferentPassword456!",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert User.objects.filter(email="mismatch@example.com").exists() is False
    assert Organization.objects.count() == initial_org_count


@pytest.mark.django_db
def test_signup_rejects_weak_password():
    initial_org_count = Organization.objects.count()
    client = APIClient()
    resp = client.post(
        "/auth/signup/",
        {
            "email": "weakpass@example.com",
            "password": "password",
            "confirm_password": "password",
        },
        format="json",
    )
    assert resp.status_code == 400
    assert User.objects.filter(email="weakpass@example.com").exists() is False
    assert Organization.objects.count() == initial_org_count
