"""Workspace-scoped API integration query and creation services."""

from __future__ import annotations

from typing import Optional

from django.db.models import QuerySet

from apps.integrations.models import ApiIntegration, ImportedOperation
from apps.users.models import Organization
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces


class IntegrationServiceError(Exception):
    """Domain error raised by API integration management services."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INTEGRATION_ERROR",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


def list_integrations_for_user(
    user,
    *,
    workspace_id: Optional[int | str] = None,
) -> QuerySet[ApiIntegration]:
    """Return workspace-scoped API integrations with related workspace and active spec revision."""
    return filter_queryset_for_user_workspaces(
        ApiIntegration.objects.select_related("workspace", "active_spec_revision"),
        user,
        workspace_field="workspace_id",
        workspace_id=workspace_id,
    ).order_by("-created_at", "id")


def get_integration_for_user(
    user,
    integration_id: int,
) -> Optional[ApiIntegration]:
    """Retrieve a single workspace-scoped API integration, or None if inaccessible."""
    return (
        filter_queryset_for_user_workspaces(
            ApiIntegration.objects.select_related("workspace", "active_spec_revision"),
            user,
            workspace_field="workspace_id",
        )
        .filter(pk=integration_id)
        .first()
    )


def create_integration_for_workspace(
    *,
    workspace_id: int,
    display_name: str,
    upstream_origin: str,
    auth_mode: str,
) -> ApiIntegration:
    """Create a workspace-owned API integration."""
    workspace = Organization.objects.filter(pk=workspace_id).first()
    if workspace is None:
        raise IntegrationServiceError(
            "Workspace not found.",
            error_code="WORKSPACE_NOT_FOUND",
            status_code=404,
        )

    return ApiIntegration.objects.create(
        workspace=workspace,
        display_name=display_name,
        upstream_origin=upstream_origin,
        auth_mode=auth_mode,
    )


def list_operations_for_integration(
    integration: ApiIntegration,
) -> QuerySet[ImportedOperation]:
    """Return ImportedOperations on an integration's active SpecRevision."""
    if integration.active_spec_revision_id is None:
        return ImportedOperation.objects.none()
    return (
        ImportedOperation.objects.filter(
            revision_id=integration.active_spec_revision_id
        )
        .select_related("revision")
        .order_by("operation_key", "id")
    )
