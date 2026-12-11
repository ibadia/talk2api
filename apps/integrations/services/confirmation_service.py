"""Server-enforced confirmation gate with atomic compare-and-swap (CAS) consumption."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import timedelta
from typing import Any, Optional

from django.conf import settings
from django.db import OperationalError
from django.utils import timezone

from apps.integrations.models import (
    ApiIntegration,
    ConfirmationStatus,
    OperationConfirmation,
)

_SQLITE_LOCK_MAX_RETRIES = 6


class ConfirmationError(Exception):
    """Raised when an operation confirmation is missing, expired, mismatched, or already consumed."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


def compute_arguments_digest(arguments: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over canonical normalized JSON arguments."""
    normalized = {} if arguments is None else arguments
    canonical = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_confirmation(
    *,
    workspace,
    actor,
    integration: ApiIntegration,
    operation_key: str,
    arguments: Any,
    target_summary: str,
    ttl_seconds: Optional[int] = None,
) -> OperationConfirmation:
    """Create a pending server-side OperationConfirmation bound to workspace, actor, operation, and args."""
    if integration.workspace_id != workspace.pk:
        raise ConfirmationError(
            "Integration does not belong to the target workspace.",
            error_code="CONFIRMATION_MISMATCH",
        )

    effective_ttl = (
        int(ttl_seconds)
        if ttl_seconds is not None
        else int(getattr(settings, "CHATBOT_CONFIRMATION_TTL_SECONDS", 300))
    )
    if effective_ttl <= 0:
        raise ConfirmationError(
            "Confirmation TTL must be a positive number of seconds.",
            error_code="INVALID_TTL",
        )

    digest = compute_arguments_digest(arguments)
    expires_at = timezone.now() + timedelta(seconds=effective_ttl)

    return OperationConfirmation.objects.create(
        workspace=workspace,
        actor=actor,
        integration=integration,
        operation_key=operation_key,
        arguments_digest=digest,
        target_summary=target_summary,
        expires_at=expires_at,
        status=ConfirmationStatus.PENDING,
    )


def _cas_consume_update(
    *,
    confirmation_id: int,
    workspace_id: int,
    actor_id: int,
    operation_key: str,
    digest: str,
    now,
) -> int:
    for attempt in range(_SQLITE_LOCK_MAX_RETRIES):
        try:
            return OperationConfirmation.objects.filter(
                id=confirmation_id,
                workspace_id=workspace_id,
                actor_id=actor_id,
                operation_key=operation_key,
                arguments_digest=digest,
                status=ConfirmationStatus.PENDING,
                consumed_at__isnull=True,
                expires_at__gt=now,
            ).update(
                status=ConfirmationStatus.CONSUMED,
                consumed_at=now,
                updated_at=now,
            )
        except OperationalError as exc:
            if "locked" in str(exc).lower() and attempt < _SQLITE_LOCK_MAX_RETRIES - 1:
                time.sleep(0.01 * (attempt + 1))
                continue
            raise
    return 0


def consume_confirmation(
    *,
    confirmation_id: int,
    workspace_id: int,
    actor_id: int,
    operation_key: str,
    arguments: Any,
) -> OperationConfirmation:
    """Atomically consume a matching pending confirmation via single-statement CAS UPDATE."""
    digest = compute_arguments_digest(arguments)
    now = timezone.now()

    updated_rows = _cas_consume_update(
        confirmation_id=confirmation_id,
        workspace_id=workspace_id,
        actor_id=actor_id,
        operation_key=operation_key,
        digest=digest,
        now=now,
    )
    if updated_rows == 1:
        return OperationConfirmation.objects.get(id=confirmation_id)

    conf = OperationConfirmation.objects.filter(id=confirmation_id).first()
    if conf is None or conf.workspace_id != workspace_id:
        raise ConfirmationError(
            "Confirmation record not found.",
            error_code="CONFIRMATION_NOT_FOUND",
        )

    if conf.actor_id != actor_id:
        raise ConfirmationError(
            "Confirmation belongs to a different actor.",
            error_code="CONFIRMATION_MISMATCH",
        )

    if conf.status == ConfirmationStatus.CONSUMED or conf.consumed_at is not None:
        raise ConfirmationError(
            "Confirmation has already been consumed.",
            error_code="CONFIRMATION_ALREADY_CONSUMED",
        )

    if conf.status == ConfirmationStatus.CANCELLED:
        raise ConfirmationError(
            "Confirmation has been cancelled.",
            error_code="CONFIRMATION_CANCELLED",
        )

    if conf.status == ConfirmationStatus.EXPIRED or conf.expires_at <= now:
        if conf.status == ConfirmationStatus.PENDING:
            OperationConfirmation.objects.filter(
                id=conf.id,
                status=ConfirmationStatus.PENDING,
            ).update(status=ConfirmationStatus.EXPIRED, updated_at=now)
        raise ConfirmationError(
            "Confirmation has expired.",
            error_code="CONFIRMATION_EXPIRED",
        )

    if conf.operation_key != operation_key or conf.arguments_digest != digest:
        raise ConfirmationError(
            "Confirmation does not match the target operation or normalized arguments.",
            error_code="CONFIRMATION_MISMATCH",
        )

    raise ConfirmationError(
        "Confirmation has already been consumed.",
        error_code="CONFIRMATION_ALREADY_CONSUMED",
    )
