from typing import List, Optional, Tuple

from django.db import transaction
from django.db.models import QuerySet

from apps.users.models import Organization, User, WorkspaceMembership, WorkspaceRole

WORKSPACE_ADMIN_ROLES = (WorkspaceRole.OWNER, WorkspaceRole.ADMIN)


def _coerce_workspace_id(workspace_id) -> Optional[int]:
    if workspace_id is None or isinstance(workspace_id, bool):
        return None
    try:
        return int(workspace_id)
    except (TypeError, ValueError):
        return None


def _is_authenticated_user(user) -> bool:
    return bool(user is not None and getattr(user, "is_authenticated", False))


def get_user_workspace_ids(user) -> List[int]:
    """Return deduplicated workspace IDs from memberships and legacy user.organization_id."""
    if not _is_authenticated_user(user):
        return []

    membership_ids = set(
        WorkspaceMembership.objects.filter(user_id=user.pk).values_list(
            "organization_id", flat=True
        )
    )
    legacy_org_id = getattr(user, "organization_id", None)
    if legacy_org_id is not None:
        membership_ids.add(legacy_org_id)

    return sorted(membership_ids)


def user_belongs_to_workspace(user, workspace_id) -> bool:
    """Check whether user belongs to workspace_id via legacy FK or WorkspaceMembership."""
    if not _is_authenticated_user(user):
        return False

    target_workspace_id = _coerce_workspace_id(workspace_id)
    if target_workspace_id is None:
        return False

    if getattr(user, "organization_id", None) == target_workspace_id:
        return True

    return WorkspaceMembership.objects.filter(
        user_id=user.pk,
        organization_id=target_workspace_id,
    ).exists()


def user_has_workspace_admin_role(user, workspace_id) -> bool:
    """Return True if user is a superuser or holds OWNER/ADMIN role in workspace_id."""
    if not _is_authenticated_user(user):
        return False

    target_workspace_id = _coerce_workspace_id(workspace_id)
    if target_workspace_id is None:
        return False

    if getattr(user, "is_superuser", False):
        return True

    return WorkspaceMembership.objects.filter(
        user_id=user.pk,
        organization_id=target_workspace_id,
        role__in=WORKSPACE_ADMIN_ROLES,
    ).exists()


def ensure_workspace_membership(
    user: User,
    organization: Organization,
    role: str = WorkspaceRole.MEMBER,
) -> Tuple[WorkspaceMembership, bool]:
    """Idempotently create or fetch a user's membership in an organization."""
    if role not in WorkspaceRole.values:
        raise ValueError(f"Invalid workspace role: {role}")

    return WorkspaceMembership.objects.get_or_create(
        user=user,
        organization=organization,
        defaults={"role": role},
    )


def provision_default_workspace_for_user(user: User) -> Organization:
    """Idempotently provision a personal OWNER workspace for a newly registered user."""
    with transaction.atomic():
        if user.organization_id is not None:
            workspace = user.organization
        else:
            workspace = Organization.objects.create(
                name=f"{user.email}'s Workspace",
            )
            user.organization = workspace
            user.save(update_fields=["organization", "updated_at"])

        ensure_workspace_membership(user, workspace, role=WorkspaceRole.OWNER)
        return workspace


def filter_queryset_for_user_workspaces(
    queryset: QuerySet,
    user,
    workspace_field: str = "workspace_id",
    workspace_id=None,
) -> QuerySet:
    """Scope queryset to workspaces accessible by user; superusers see all unless scoped."""
    if not _is_authenticated_user(user):
        return queryset.none()

    if workspace_id is not None:
        target_workspace_id = _coerce_workspace_id(workspace_id)
        if target_workspace_id is None:
            return queryset.none()

        if getattr(user, "is_superuser", False):
            return queryset.filter(**{workspace_field: target_workspace_id})

        if not user_belongs_to_workspace(user, target_workspace_id):
            return queryset.none()

        return queryset.filter(**{workspace_field: target_workspace_id})

    if getattr(user, "is_superuser", False):
        return queryset

    workspace_ids = get_user_workspace_ids(user)
    if not workspace_ids:
        return queryset.none()

    return queryset.filter(**{f"{workspace_field}__in": workspace_ids})
