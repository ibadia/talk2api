from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError
from rest_framework.test import APIRequestFactory

from apps.users.factories import UserFactory
from apps.users.models import Organization, WorkspaceMembership, WorkspaceRole
from apps.users.permissions import IsWorkspaceAdmin, IsWorkspaceMember
from apps.users.services.workspace_service import (
    ensure_workspace_membership,
    filter_queryset_for_user_workspaces,
    get_user_workspace_ids,
    user_belongs_to_workspace,
    user_has_workspace_admin_role,
)


def _make_request(user, path="/", query_params=None):
    factory = APIRequestFactory()
    request = factory.get(path, data=query_params or {})
    request.user = user
    request.query_params = request.GET
    return request


def test_two_workspace_isolation_filters_querysets_and_allows_superuser_scope():
    ws_a = Organization.objects.create(name="Workspace A")
    ws_b = Organization.objects.create(name="Workspace B")
    user_a = UserFactory.create(email="alice@ws-a.example.com")
    user_b = UserFactory.create(email="bob@ws-b.example.com")
    unassigned = UserFactory.create(email="lonely@example.com")
    superuser = UserFactory.create(email="root@example.com", is_superuser=True)

    ensure_workspace_membership(user_a, ws_a, role=WorkspaceRole.MEMBER)
    ensure_workspace_membership(user_b, ws_b, role=WorkspaceRole.MEMBER)

    base_qs = Organization.objects.all()

    assert list(filter_queryset_for_user_workspaces(base_qs, user_a, "id")) == [ws_a]
    assert list(filter_queryset_for_user_workspaces(base_qs, user_b, "id")) == [ws_b]
    assert list(filter_queryset_for_user_workspaces(base_qs, unassigned, "id")) == []
    assert (
        list(filter_queryset_for_user_workspaces(base_qs, AnonymousUser(), "id")) == []
    )
    assert (
        list(
            filter_queryset_for_user_workspaces(
                base_qs, user_a, "id", workspace_id=ws_b.id
            )
        )
        == []
    )
    assert list(
        filter_queryset_for_user_workspaces(base_qs, user_a, "id", workspace_id=ws_a.id)
    ) == [ws_a]
    assert (
        list(
            filter_queryset_for_user_workspaces(
                base_qs, user_a, "id", workspace_id="invalid"
            )
        )
        == []
    )

    all_for_superuser = set(
        filter_queryset_for_user_workspaces(base_qs, superuser, "id").values_list(
            "id", flat=True
        )
    )
    assert {ws_a.id, ws_b.id}.issubset(all_for_superuser)
    assert list(
        filter_queryset_for_user_workspaces(
            base_qs, superuser, "id", workspace_id=ws_b.id
        )
    ) == [ws_b]


def test_multi_workspace_membership_and_legacy_organization_fk(
    django_assert_num_queries,
):
    ws_a = Organization.objects.create(name="Workspace A")
    ws_b = Organization.objects.create(name="Workspace B")
    user = UserFactory.create(email="multi@example.com", organization=ws_a)

    membership_b, created_first = ensure_workspace_membership(
        user, ws_b, role=WorkspaceRole.ADMIN
    )
    membership_b_again, created_second = ensure_workspace_membership(
        user, ws_b, role=WorkspaceRole.MEMBER
    )
    ensure_workspace_membership(user, ws_a, role=WorkspaceRole.MEMBER)

    assert created_first is True
    assert created_second is False
    assert membership_b.pk == membership_b_again.pk
    assert membership_b_again.role == WorkspaceRole.ADMIN
    assert str(ws_a) == "Workspace A"
    assert "multi@example.com" in str(membership_b)

    with django_assert_num_queries(1):
        workspace_ids = get_user_workspace_ids(user)
    assert workspace_ids == sorted([ws_a.id, ws_b.id])
    assert get_user_workspace_ids(AnonymousUser()) == []

    with pytest.raises(ValueError):
        ensure_workspace_membership(user, ws_a, role="invalid_role")

    with pytest.raises(IntegrityError):
        WorkspaceMembership.objects.create(user=user, organization=ws_b)


def test_non_member_denied_by_workspace_member_permission():
    ws_a = Organization.objects.create(name="Workspace A")
    ws_b = Organization.objects.create(name="Workspace B")
    member_a = UserFactory.create(email="member_a@example.com")
    superuser = UserFactory.create(email="super@example.com", is_superuser=True)
    ensure_workspace_membership(member_a, ws_a, role=WorkspaceRole.MEMBER)

    perm = IsWorkspaceMember()
    view_a = SimpleNamespace(kwargs={"workspace_id": ws_a.id})
    view_b = SimpleNamespace(kwargs={"workspace_id": ws_b.id})
    view_none = SimpleNamespace(kwargs={})

    assert perm.has_permission(_make_request(AnonymousUser()), view_a) is False
    assert perm.has_permission(_make_request(member_a), view_a) is True
    assert perm.has_permission(_make_request(member_a), view_b) is False
    assert perm.has_permission(_make_request(superuser), view_b) is True
    assert perm.has_permission(_make_request(member_a), view_none) is True
    assert (
        perm.has_permission(
            _make_request(member_a, query_params={"workspace_id": str(ws_b.id)}),
            view_none,
        )
        is False
    )

    obj_a = SimpleNamespace(workspace_id=ws_a.id)
    obj_b = SimpleNamespace(organization_id=ws_b.id)
    obj_empty = SimpleNamespace()

    assert perm.has_object_permission(_make_request(member_a), view_none, obj_a) is True
    assert (
        perm.has_object_permission(_make_request(member_a), view_none, obj_b) is False
    )
    assert perm.has_object_permission(_make_request(member_a), view_none, ws_a) is True
    assert (
        perm.has_object_permission(_make_request(member_a), view_none, obj_empty)
        is False
    )
    assert (
        perm.has_object_permission(_make_request(AnonymousUser()), view_none, obj_a)
        is False
    )


def test_workspace_admin_role_and_permission_checks():
    ws_a = Organization.objects.create(name="Workspace A")
    ws_b = Organization.objects.create(name="Workspace B")
    owner = UserFactory.create(email="owner@example.com")
    admin = UserFactory.create(email="admin@example.com")
    member = UserFactory.create(email="member@example.com")
    outsider = UserFactory.create(email="outsider@example.com")
    superuser = UserFactory.create(email="superuser@example.com", is_superuser=True)

    ensure_workspace_membership(owner, ws_a, role=WorkspaceRole.OWNER)
    ensure_workspace_membership(admin, ws_a, role=WorkspaceRole.ADMIN)
    ensure_workspace_membership(member, ws_a, role=WorkspaceRole.MEMBER)

    assert user_has_workspace_admin_role(owner, ws_a.id) is True
    assert user_has_workspace_admin_role(admin, ws_a.id) is True
    assert user_has_workspace_admin_role(superuser, ws_b.id) is True
    assert user_has_workspace_admin_role(member, ws_a.id) is False
    assert user_has_workspace_admin_role(outsider, ws_a.id) is False
    assert user_has_workspace_admin_role(AnonymousUser(), ws_a.id) is False
    assert user_has_workspace_admin_role(owner, "not-an-int") is False

    perm = IsWorkspaceAdmin()
    view_a = SimpleNamespace(kwargs={"workspace_id": ws_a.id})
    view_none = SimpleNamespace(kwargs={})

    assert perm.has_permission(_make_request(AnonymousUser()), view_a) is False
    assert perm.has_permission(_make_request(owner), view_a) is True
    assert perm.has_permission(_make_request(admin), view_a) is True
    assert perm.has_permission(_make_request(member), view_a) is False
    assert perm.has_permission(_make_request(superuser), view_none) is True
    assert perm.has_permission(_make_request(admin), view_none) is True
    assert perm.has_permission(_make_request(member), view_none) is False

    obj_a = SimpleNamespace(workspace_id=ws_a.id)
    obj_b = SimpleNamespace(workspace_id=ws_b.id)
    assert perm.has_object_permission(_make_request(owner), view_none, obj_a) is True
    assert perm.has_object_permission(_make_request(admin), view_none, obj_b) is False
    assert perm.has_object_permission(_make_request(member), view_none, obj_a) is False
    assert (
        perm.has_object_permission(_make_request(AnonymousUser()), view_none, obj_a)
        is False
    )
    assert (
        perm.has_object_permission(_make_request(owner), view_none, SimpleNamespace())
        is False
    )


def test_workspace_membership_check_executes_single_sql_query(
    django_assert_num_queries,
):
    ws_a = Organization.objects.create(name="Workspace A")
    ws_b = Organization.objects.create(name="Workspace B")
    member = UserFactory.create(email="single_query@example.com")
    legacy_user = UserFactory.create(email="legacy@example.com", organization=ws_a)
    ensure_workspace_membership(member, ws_a, role=WorkspaceRole.MEMBER)

    with django_assert_num_queries(1):
        assert user_belongs_to_workspace(member, ws_a.id) is True

    with django_assert_num_queries(1):
        assert user_belongs_to_workspace(member, ws_b.id) is False

    with django_assert_num_queries(0):
        assert user_belongs_to_workspace(legacy_user, ws_a.id) is True

    assert user_belongs_to_workspace(AnonymousUser(), ws_a.id) is False
    assert user_belongs_to_workspace(member, None) is False
    assert user_belongs_to_workspace(member, True) is False
    assert user_belongs_to_workspace(member, "bad-id") is False
