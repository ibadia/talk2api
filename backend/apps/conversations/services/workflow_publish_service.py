"""Publish-time validation and atomic publication of declarative WorkflowRevisions."""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.db.models import Max, QuerySet
from django.utils import timezone

from apps.conversations.models import WorkflowRevision
from apps.integrations.models import Assistant, OperationGrant
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces
from chatbot_core.importer.types import ToolDescriptor
from chatbot_core.workflow.types import (
    CallOperationStep,
    CheckJobStatusStep,
    ConfirmActionStep,
    WorkflowDefinition,
    WorkflowParseError,
    parse_workflow_definition,
)
from chatbot_core.workflow.validator import validate_workflow_definition


class WorkflowValidationError(Exception):
    """Raised when a workflow definition fails parsing or static publish-time validation."""

    def __init__(
        self,
        message: str,
        *,
        errors: list[dict[str, str]] | None = None,
        error_code: str = "WORKFLOW_VALIDATION_ERROR",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.errors = list(errors or [])
        self.error_code = error_code


def extract_referenced_operation_keys(definition: WorkflowDefinition) -> list[str]:
    """Return sorted unique operation_keys referenced across all workflow steps."""
    keys: set[str] = set()
    for step in definition.steps.values():
        if isinstance(step, (CallOperationStep, CheckJobStatusStep)):
            if step.operation_key.strip():
                keys.add(step.operation_key.strip())
        elif isinstance(step, ConfirmActionStep) and step.operation_key:
            if step.operation_key.strip():
                keys.add(step.operation_key.strip())
    return sorted(keys)


def get_granted_operations_for_assistant(
    assistant: Assistant,
) -> dict[str, ToolDescriptor]:
    """Fetch enabled OperationGrants on the assistant's active revision as ToolDescriptors."""
    if not assistant.active_revision_id:
        return {}

    grants = OperationGrant.objects.select_related("imported_operation").filter(
        assistant_revision_id=assistant.active_revision_id,
        is_enabled=True,
    )
    return {
        grant.imported_operation.operation_key: grant.imported_operation.to_tool_descriptor()
        for grant in grants
    }


def validate_workflow_for_assistant(
    assistant: Assistant,
    definition_dict: dict[str, Any],
) -> tuple[WorkflowDefinition, list[str]]:
    """Parse and statically validate a workflow JSON dict against the assistant's active grants."""
    try:
        definition = parse_workflow_definition(definition_dict)
    except WorkflowParseError as exc:
        raise WorkflowValidationError(
            f"Invalid workflow schema: {exc}",
            errors=[{"code": "parse_error", "path": "", "message": str(exc)}],
        ) from exc

    if not assistant.active_revision_id:
        raise WorkflowValidationError(
            "Assistant must have an active published revision before publishing a workflow.",
            errors=[
                {
                    "code": "no_active_revision",
                    "path": "assistant",
                    "message": "Assistant has no active published revision.",
                }
            ],
        )

    granted_operations = get_granted_operations_for_assistant(assistant)
    report = validate_workflow_definition(definition, granted_operations)
    if not report.valid:
        raise WorkflowValidationError(
            "Workflow definition failed publish-time static validation.",
            errors=[issue.to_dict() for issue in report.errors],
        )

    return definition, extract_referenced_operation_keys(definition)


def publish_workflow_revision(
    assistant: Assistant,
    *,
    actor,
    definition_dict: dict[str, Any],
) -> WorkflowRevision:
    """Validate and atomically publish a new versioned WorkflowRevision for an assistant."""
    definition, referenced_keys = validate_workflow_for_assistant(
        assistant,
        definition_dict,
    )
    now = timezone.now()

    with transaction.atomic():
        max_version = (
            WorkflowRevision.objects.filter(
                assistant=assistant,
                workflow_key=definition.workflow_key,
            ).aggregate(max_v=Max("version_number"))["max_v"]
            or 0
        )
        revision = WorkflowRevision.objects.create(
            workspace_id=assistant.workspace_id,
            assistant=assistant,
            workflow_key=definition.workflow_key,
            format_version=definition.format_version,
            version_number=max_version + 1,
            definition=dict(definition_dict),
            referenced_operation_keys=referenced_keys,
            is_published=True,
            published_by=(actor if getattr(actor, "is_authenticated", False) else None),
            published_at=now,
        )
    return revision


def get_accessible_assistant_for_user(user, assistant_id: int) -> Assistant | None:
    """Return an Assistant scoped to the caller's accessible workspaces, or None."""
    return (
        filter_queryset_for_user_workspaces(
            Assistant.objects.select_related("workspace", "active_revision"),
            user,
            workspace_field="workspace_id",
        )
        .filter(pk=assistant_id)
        .first()
    )


def list_published_workflows_for_assistant(
    assistant: Assistant,
) -> QuerySet[WorkflowRevision]:
    """Return published WorkflowRevisions for an assistant ordered by key and latest version."""
    return WorkflowRevision.objects.filter(
        assistant=assistant,
        is_published=True,
    ).order_by("workflow_key", "-version_number", "-id")


def dry_run_validate_workflow_for_assistant(
    assistant: Assistant,
    definition_dict: dict[str, Any],
) -> dict[str, Any]:
    """Validate a candidate workflow definition without publishing a revision."""
    try:
        definition, referenced_keys = validate_workflow_for_assistant(
            assistant,
            definition_dict,
        )
    except WorkflowValidationError as exc:
        return {
            "valid": False,
            "errors": exc.errors,
        }

    return {
        "valid": True,
        "workflow_key": definition.workflow_key,
        "referenced_operation_keys": referenced_keys,
        "errors": [],
    }
