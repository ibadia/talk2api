"""Atomic assistant revision publication and operation grant revocation services."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.integrations.models import (
    Assistant,
    AssistantRevision,
    ImportedOperation,
    OperationActionPolicy,
    OperationExposureMode,
    OperationGrant,
    OperationSupportStatus,
)
from chatbot_core.importer.diff import diff_spec_revisions


class PublishError(Exception):
    """Base error raised when publishing an assistant revision fails validation."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "PUBLISH_ERROR",
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.details = details or {}


class CrossWorkspacePublicationError(PublishError):
    """Raised when an assistant attempts to grant an operation from another workspace."""

    def __init__(
        self,
        message: str,
        *,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            message,
            error_code="CROSS_WORKSPACE_GRANT",
            details=details,
        )


class IncompatiblePublishError(PublishError):
    """Raised when granted or referenced operations are unsupported, stale, deleted, or breaking."""

    def __init__(
        self,
        message: str,
        *,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(
            message,
            error_code="INCOMPATIBLE_PUBLISH",
            details=details,
        )


@dataclass(frozen=True)
class GrantSpec:
    """Normalized specification for a single OperationGrant to publish."""

    imported_operation_id: int
    exposure_mode: str = OperationExposureMode.DIRECT
    action_policy: str = OperationActionPolicy.READ
    require_confirmation: bool = False
    is_enabled: bool = True


def _coerce_grant_spec(raw: GrantSpec | dict[str, Any]) -> GrantSpec:
    if isinstance(raw, GrantSpec):
        spec = raw
    elif isinstance(raw, dict):
        op_obj = raw.get("imported_operation")
        op_id = raw.get("imported_operation_id")
        if op_id is None and op_obj is not None:
            op_id = op_obj.pk if isinstance(op_obj, ImportedOperation) else int(op_obj)
        if op_id is None:
            raise IncompatiblePublishError(
                "Grant specification is missing 'imported_operation_id'.",
                details={"reason": "missing_operation_id"},
            )
        spec = GrantSpec(
            imported_operation_id=int(op_id),
            exposure_mode=str(
                raw.get("exposure_mode", OperationExposureMode.DIRECT)
            ).lower(),
            action_policy=str(
                raw.get("action_policy", OperationActionPolicy.READ)
            ).lower(),
            require_confirmation=bool(raw.get("require_confirmation", False)),
            is_enabled=bool(raw.get("is_enabled", True)),
        )
    else:
        raise IncompatiblePublishError(
            f"Unsupported grant specification type: {type(raw).__name__}."
        )

    if spec.exposure_mode not in OperationExposureMode.values:
        raise IncompatiblePublishError(
            f"Invalid exposure_mode '{spec.exposure_mode}'.",
            details={"exposure_mode": spec.exposure_mode},
        )
    if spec.action_policy not in OperationActionPolicy.values:
        raise IncompatiblePublishError(
            f"Invalid action_policy '{spec.action_policy}'.",
            details={"action_policy": spec.action_policy},
        )
    return spec


def _check_breaking_revision_upgrade(
    assistant: Assistant,
    new_ops_by_id: dict[int, ImportedOperation],
    normalized_specs: list[GrantSpec],
) -> None:
    """Detect removed or breaking previously granted operations when an integration's active revision changed."""
    if not assistant.active_revision_id:
        return

    previous_grants = list(
        OperationGrant.objects.filter(
            assistant_revision_id=assistant.active_revision_id,
            is_enabled=True,
        ).select_related(
            "imported_operation",
            "imported_operation__revision",
            "imported_operation__revision__integration",
            "imported_operation__revision__integration__active_spec_revision",
        )
    )
    if not previous_grants:
        return

    # Group previous enabled grants by integration and previous spec revision.
    prev_by_integration: dict[int, list[OperationGrant]] = {}
    for grant in previous_grants:
        integration_id = grant.imported_operation.revision.integration_id
        prev_by_integration.setdefault(integration_id, []).append(grant)

    new_enabled_keys_by_integration: dict[int, set[str]] = {}
    for spec in normalized_specs:
        if not spec.is_enabled:
            continue
        op = new_ops_by_id[spec.imported_operation_id]
        new_enabled_keys_by_integration.setdefault(
            op.revision.integration_id, set()
        ).add(op.operation_key)

    breaking_operations: list[dict[str, Any]] = []
    for integration_id, grants in prev_by_integration.items():
        integration = grants[0].imported_operation.revision.integration
        active_rev = integration.active_spec_revision
        prev_rev = grants[0].imported_operation.revision
        if active_rev is None or active_rev.id == prev_rev.id:
            continue

        prev_descriptors = [op.to_tool_descriptor() for op in prev_rev.operations.all()]
        new_descriptors = [
            op.to_tool_descriptor() for op in active_rev.operations.all()
        ]
        spec_diff = diff_spec_revisions(prev_descriptors, new_descriptors)
        breaking_set = set(spec_diff.breaking_keys)
        if not breaking_set:
            continue

        prev_granted_keys = {g.imported_operation.operation_key for g in grants}
        affected_keys = sorted(prev_granted_keys & breaking_set)
        if affected_keys:
            for key in affected_keys:
                matching_items = [
                    item
                    for item in (
                        spec_diff.removed + spec_diff.changed + spec_diff.unsupported
                    )
                    if item.operation_key == key and item.is_breaking
                ]
                reasons = []
                for item in matching_items:
                    reasons.extend(item.reasons)
                breaking_operations.append(
                    {
                        "integration_id": integration_id,
                        "operation_key": key,
                        "reasons": reasons
                        or ["Operation changed incompatibly or was removed."],
                    }
                )

    if breaking_operations:
        raise IncompatiblePublishError(
            "Cannot publish assistant revision because previously granted operations were removed or changed incompatibly in the new spec revision.",
            details={"breaking_operations": breaking_operations},
        )


def publish_assistant_revision(
    assistant: Assistant,
    *,
    actor,
    system_prompt: str = "",
    model_settings: Optional[dict[str, Any]] = None,
    grant_specs: Sequence[GrantSpec | dict[str, Any]] = (),
    workflow_operation_keys: Optional[Iterable[str]] = None,
    allow_breaking: bool = False,
) -> AssistantRevision:
    """Validate grants and atomically publish a new AssistantRevision, flipping active_revision."""
    normalized_specs = [_coerce_grant_spec(item) for item in grant_specs]

    seen_op_ids: set[int] = set()
    for spec in normalized_specs:
        if spec.imported_operation_id in seen_op_ids:
            raise IncompatiblePublishError(
                f"Duplicate operation grant for imported_operation_id={spec.imported_operation_id}.",
                details={"duplicate_operation_id": spec.imported_operation_id},
            )
        seen_op_ids.add(spec.imported_operation_id)

    ops_qs = ImportedOperation.objects.filter(id__in=seen_op_ids).select_related(
        "revision",
        "revision__integration",
    )
    ops_by_id = {op.id: op for op in ops_qs}

    missing_ids = sorted(seen_op_ids - set(ops_by_id.keys()))
    if missing_ids:
        raise IncompatiblePublishError(
            f"Referenced imported operation(s) not found: {missing_ids}.",
            details={"missing_operation_ids": missing_ids},
        )

    unsupported_ops: list[str] = []
    inactive_revision_ops: list[str] = []
    enabled_operation_keys: set[str] = set()

    for spec in normalized_specs:
        op = ops_by_id[spec.imported_operation_id]
        integration = op.revision.integration

        if integration.workspace_id != assistant.workspace_id:
            raise CrossWorkspacePublicationError(
                f"Operation '{op.operation_key}' belongs to workspace {integration.workspace_id}, "
                f"not assistant workspace {assistant.workspace_id}.",
                details={
                    "operation_key": op.operation_key,
                    "operation_workspace_id": integration.workspace_id,
                    "assistant_workspace_id": assistant.workspace_id,
                },
            )

        if spec.is_enabled and op.support_status != OperationSupportStatus.SUPPORTED:
            unsupported_ops.append(op.operation_key)

        if integration.active_spec_revision_id != op.revision_id:
            inactive_revision_ops.append(op.operation_key)

        if spec.is_enabled:
            enabled_operation_keys.add(op.operation_key)

    if unsupported_ops:
        raise IncompatiblePublishError(
            f"Cannot enable unsupported operation(s): {', '.join(sorted(unsupported_ops))}.",
            details={"unsupported_operations": sorted(unsupported_ops)},
        )

    if inactive_revision_ops:
        raise IncompatiblePublishError(
            f"Cannot grant operation(s) from inactive spec revision(s): {', '.join(sorted(inactive_revision_ops))}.",
            details={"inactive_revision_operations": sorted(inactive_revision_ops)},
        )

    if workflow_operation_keys is not None:
        required_workflow_keys = {str(key) for key in workflow_operation_keys if key}
        missing_workflow_keys = sorted(required_workflow_keys - enabled_operation_keys)
        if missing_workflow_keys:
            raise IncompatiblePublishError(
                f"Workflow references missing or ungranted operation(s): {', '.join(missing_workflow_keys)}.",
                details={"missing_workflow_operations": missing_workflow_keys},
            )

    if not allow_breaking:
        _check_breaking_revision_upgrade(assistant, ops_by_id, normalized_specs)

    now = timezone.now()
    with transaction.atomic():
        max_version = (
            AssistantRevision.objects.filter(assistant=assistant).aggregate(
                max_v=Max("version_number")
            )["max_v"]
            or 0
        )
        revision = AssistantRevision.objects.create(
            assistant=assistant,
            version_number=max_version + 1,
            system_prompt=system_prompt,
            model_settings=dict(model_settings or {}),
            published_by=actor if getattr(actor, "is_authenticated", False) else None,
            published_at=now,
            is_published=True,
        )

        OperationGrant.objects.bulk_create(
            [
                OperationGrant(
                    assistant_revision=revision,
                    imported_operation=ops_by_id[spec.imported_operation_id],
                    exposure_mode=spec.exposure_mode,
                    action_policy=spec.action_policy,
                    require_confirmation=(
                        True
                        if spec.action_policy == OperationActionPolicy.DESTRUCTIVE
                        else spec.require_confirmation
                    ),
                    is_enabled=spec.is_enabled,
                )
                for spec in normalized_specs
            ]
        )

        assistant.active_revision = revision
        assistant.save(update_fields=["active_revision", "updated_at"])

    return revision


def revoke_operation_grant(grant: OperationGrant) -> OperationGrant:
    """Immediately disable an OperationGrant so active runs see the revocation on next dispatch."""
    now = timezone.now()
    OperationGrant.objects.filter(pk=grant.pk).update(
        is_enabled=False,
        updated_at=now,
    )
    grant.is_enabled = False
    grant.updated_at = now
    return grant
