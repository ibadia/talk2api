import importlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.contrib import admin
from django.test import RequestFactory, override_settings
from rest_framework.test import APIRequestFactory

import utils.redis.locker as locker_module
from apps.users.factories import UserFactory
from apps.users.models import Organization, User, WorkspaceMembership, WorkspaceRole
from apps.users.permissions import IsWorkspaceAdmin, IsWorkspaceMember
from apps.users.services.workspace_service import ensure_workspace_membership


def test_locker_import_with_none_or_empty_broker_url_does_not_raise():
    try:
        with override_settings(CELERY_BROKER_URL=None):
            reloaded = importlib.reload(locker_module)
            assert reloaded.redis_client is None
            with pytest.raises(RuntimeError):
                reloaded.acquire_lock("test-lock")
            assert reloaded.release_lock("test-lock") is None

        with override_settings(CELERY_BROKER_URL=""):
            reloaded = importlib.reload(locker_module)
            assert reloaded.redis_client is None
    finally:
        importlib.reload(locker_module)


def test_locker_acquires_and_releases_lock_when_redis_broker_configured():
    fake_client = MagicMock()
    fake_client.set.return_value = True

    try:
        with override_settings(CELERY_BROKER_URL="redis://localhost:6379/0"):
            with patch(
                "redis.StrictRedis.from_url", return_value=fake_client
            ) as from_url:
                reloaded = importlib.reload(locker_module)
                from_url.assert_called_once_with("redis://localhost:6379/0")
                assert reloaded.redis_client is fake_client

                assert reloaded.acquire_lock("my-lock", lock_timeout=30) is True
                fake_client.set.assert_called_once_with(
                    "my-lock", "locked", ex=30, nx=True
                )

                reloaded.release_lock("my-lock")
                fake_client.delete.assert_called_once_with("my-lock")
    finally:
        importlib.reload(locker_module)


def test_admin_registers_organization_and_workspace_membership():
    assert Organization in admin.site._registry
    assert WorkspaceMembership in admin.site._registry
    assert User in admin.site._registry

    user_admin = admin.site._registry[User]
    org_admin = admin.site._registry[Organization]
    membership_admin = admin.site._registry[WorkspaceMembership]

    fieldset_fields = [
        field
        for _, section in user_admin.fieldsets
        for field in section.get("fields", ())
    ]
    add_fieldset_fields = [
        field
        for _, section in user_admin.add_fieldsets
        for field in section.get("fields", ())
    ]
    assert "organization" in fieldset_fields
    assert "organization" in add_fieldset_fields

    staff_user = UserFactory.create(
        email="staff@example.com", is_staff=True, is_superuser=True
    )
    org = Organization.objects.create(name="Admin Org")
    ensure_workspace_membership(staff_user, org, role=WorkspaceRole.OWNER)

    request = RequestFactory().get("/admin/")
    request.user = staff_user

    assert org in list(org_admin.get_queryset(request))
    assert staff_user in list(user_admin.get_queryset(request))
    assert membership_admin.get_queryset(request).count() == 1


def test_permissions_extract_workspace_from_view_methods_and_related_objects():
    ws_a = Organization.objects.create(name="Workspace A")
    user = UserFactory.create(email="helper@example.com")
    ensure_workspace_membership(user, ws_a, role=WorkspaceRole.OWNER)

    request = APIRequestFactory().get("/")
    request.user = user
    request.query_params = request.GET

    view_with_method = SimpleNamespace(get_workspace_id=lambda req: ws_a.id, kwargs={})
    view_with_custom_kwarg = SimpleNamespace(
        workspace_kwarg="org_pk", kwargs={"org_pk": ws_a.id}
    )

    member_perm = IsWorkspaceMember()
    admin_perm = IsWorkspaceAdmin()

    assert member_perm.has_permission(request, view_with_method) is True
    assert admin_perm.has_permission(request, view_with_custom_kwarg) is True

    obj_with_workspace = SimpleNamespace(workspace=ws_a)
    obj_with_org = SimpleNamespace(organization=ws_a)
    assert (
        member_perm.has_object_permission(request, view_with_method, obj_with_workspace)
        is True
    )
    assert (
        admin_perm.has_object_permission(request, view_with_method, obj_with_org)
        is True
    )
