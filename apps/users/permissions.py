from typing import Optional

from rest_framework.permissions import BasePermission

from apps.users.models import Organization, WorkspaceMembership
from apps.users.services.workspace_service import (
    WORKSPACE_ADMIN_ROLES,
    user_belongs_to_workspace,
    user_has_workspace_admin_role,
)


def _extract_workspace_id_from_view(request, view) -> Optional[int]:
    get_workspace_id = getattr(view, "get_workspace_id", None)
    if callable(get_workspace_id):
        resolved = get_workspace_id(request)
        if resolved is not None:
            return resolved

    kwargs = getattr(view, "kwargs", None) or {}
    custom_kwarg = getattr(view, "workspace_kwarg", None)
    candidate_keys = [custom_kwarg] if custom_kwarg else []
    candidate_keys.extend(["workspace_id", "organization_id"])

    for key in candidate_keys:
        if key in kwargs and kwargs[key] is not None:
            return kwargs[key]

    query_params = getattr(request, "query_params", None)
    if query_params is not None:
        param_value = query_params.get("workspace_id")
        if param_value is not None:
            return param_value

    return None


def _extract_workspace_id_from_object(obj) -> Optional[int]:
    if isinstance(obj, Organization):
        return obj.pk

    for attr in ("workspace_id", "organization_id"):
        value = getattr(obj, attr, None)
        if value is not None:
            return value

    for attr in ("workspace", "organization"):
        related = getattr(obj, attr, None)
        if related is not None:
            related_pk = getattr(related, "pk", None)
            if related_pk is not None:
                return related_pk

    return None


class IsWorkspaceMember(BasePermission):
    """Allow access only to authenticated members (or superusers) of the target workspace."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False

        workspace_id = _extract_workspace_id_from_view(request, view)
        if workspace_id is None:
            return True

        return bool(user.is_superuser or user_belongs_to_workspace(user, workspace_id))

    def has_object_permission(self, request, view, obj):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False

        workspace_id = _extract_workspace_id_from_object(obj)
        if workspace_id is None:
            return False

        return bool(user.is_superuser or user_belongs_to_workspace(user, workspace_id))


class IsWorkspaceAdmin(BasePermission):
    """Allow access only to superusers or workspace OWNER/ADMIN members."""

    def has_permission(self, request, view):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False

        if user.is_superuser:
            return True

        workspace_id = _extract_workspace_id_from_view(request, view)
        if workspace_id is not None:
            return user_has_workspace_admin_role(user, workspace_id)

        return WorkspaceMembership.objects.filter(
            user_id=user.pk,
            role__in=WORKSPACE_ADMIN_ROLES,
        ).exists()

    def has_object_permission(self, request, view, obj):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False

        workspace_id = _extract_workspace_id_from_object(obj)
        if workspace_id is None:
            return False

        return user_has_workspace_admin_role(user, workspace_id)
