"""Workspace-scoped Assistant query and creation services with N+1-free prefetching."""

from __future__ import annotations

from typing import Optional

from django.db.models import Count, Prefetch, Q, QuerySet

from apps.integrations.models import Assistant, OperationGrant
from apps.users.models import Organization
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces


class AssistantServiceError(Exception):
    """Domain error raised by assistant management services."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "ASSISTANT_ERROR",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


def _published_workflows_prefetch() -> Prefetch:
    from apps.conversations.models import WorkflowRevision

    return Prefetch(
        "workflow_revisions",
        queryset=WorkflowRevision.objects.filter(is_published=True).order_by(
            "workflow_key", "-version_number", "-id"
        ),
        to_attr="published_workflows",
    )


def list_assistants_for_user(
    user,
    *,
    workspace_id: Optional[int | str] = None,
) -> QuerySet[Assistant]:
    """Return workspace-scoped Assistants annotated with active grant counts and published workflows."""
    base_qs = (
        Assistant.objects.select_related("workspace", "active_revision")
        .annotate(
            grants_count=Count(
                "active_revision__operation_grants",
                filter=Q(active_revision__operation_grants__is_enabled=True),
                distinct=True,
            )
        )
        .prefetch_related(_published_workflows_prefetch())
    )
    return filter_queryset_for_user_workspaces(
        base_qs,
        user,
        workspace_field="workspace_id",
        workspace_id=workspace_id,
    ).order_by("-created_at", "id")


def get_assistant_detail_for_user(
    user,
    assistant_id: int,
) -> Optional[Assistant]:
    """Retrieve a single workspace-scoped Assistant with prefetched active grants and published workflows."""
    grants_prefetch = Prefetch(
        "active_revision__operation_grants",
        queryset=OperationGrant.objects.select_related(
            "imported_operation",
            "imported_operation__revision",
        ).order_by("id"),
        to_attr="prefetched_operation_grants",
    )
    qs = (
        filter_queryset_for_user_workspaces(
            Assistant.objects.select_related("workspace", "active_revision"),
            user,
            workspace_field="workspace_id",
        )
        .prefetch_related(grants_prefetch, _published_workflows_prefetch())
        .filter(pk=assistant_id)
    )
    return qs.first()


def create_assistant_for_workspace(
    *,
    workspace_id: int,
    name: str,
    description: str = "",
) -> Assistant:
    """Create a new Assistant in the specified workspace."""
    workspace = Organization.objects.filter(pk=workspace_id).first()
    if workspace is None:
        raise AssistantServiceError(
            "Workspace not found.",
            error_code="WORKSPACE_NOT_FOUND",
            status_code=404,
        )

    assistant = Assistant.objects.create(
        workspace=workspace,
        name=name.strip(),
        description=(description or "").strip(),
    )
    assistant.grants_count = 0
    assistant.published_workflows = []
    return assistant
