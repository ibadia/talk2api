"""SSRF-safe HTTP operation executor with server confirmation gate, execution claims, and audit redaction."""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

import httpx
from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.integrations.models import (
    Assistant,
    AttemptStatus,
    IntegrationAuthMode,
    OperationAttempt,
    OperationExposureMode,
    OperationGrant,
    OperationSupportStatus,
)
from apps.integrations.services.confirmation_service import (
    ConfirmationError,
    compute_arguments_digest,
    consume_confirmation,
)
from apps.integrations.services.ssrf_guard import (
    SsrfBlockedError,
    SsrfPolicy,
    canonicalize_origin,
    validate_outbound_url,
)
from chatbot_core.importer.parser import validate_operation_arguments
from chatbot_core.workflow.pointer import (
    PointerResolutionError,
    resolve_json_pointer,
)

logger = logging.getLogger(__name__)

_MUTATION_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SENSITIVE_KEY_TOKENS = (
    "authorization",
    "proxy-authorization",
    "bearer",
    "api_key",
    "apikey",
    "x-api-key",
    "token",
    "secret",
    "password",
    "passwd",
    "cookie",
    "set-cookie",
    "credential",
)
_BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_UNRESOLVED_TEMPLATE_RE = re.compile(r"\{[^}]+\}")
_SQLITE_LOCK_MAX_RETRIES = 6


def _is_sensitive_key(key: str) -> bool:
    lowered = str(key).strip().lower()
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def sanitize_for_audit(
    payload: Any,
    secrets_to_strip: Iterable[str] = (),
) -> Any:
    """Recursively scrub sensitive keys, Bearer headers, and explicit secret values from audit payloads."""
    cleaned_secrets = [
        str(secret) for secret in secrets_to_strip if secret and isinstance(secret, str)
    ]
    configured_openai_key = getattr(settings, "OPENAI_API_KEY", "")
    if (
        configured_openai_key
        and isinstance(configured_openai_key, str)
        and len(configured_openai_key.strip()) >= 4
    ):
        cleaned_secrets.append(configured_openai_key.strip())

    def _scrub_str(text: str) -> str:
        result = _BEARER_PATTERN.sub("Bearer [REDACTED]", text)
        for secret in cleaned_secrets:
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        return result

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            sanitized: dict[str, Any] = {}
            for key, value in node.items():
                key_str = _scrub_str(str(key))
                if _is_sensitive_key(key_str):
                    sanitized[key_str] = "[REDACTED]"
                else:
                    sanitized[key_str] = _walk(value)
            return sanitized
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, tuple):
            return [_walk(item) for item in node]
        if isinstance(node, str):
            return _scrub_str(node)
        return node

    return _walk(payload)


@dataclass
class ExecutionContext:
    """Caller execution context; upstream_bearer_token is excluded from repr and never persisted."""

    workspace_id: int
    actor: Any
    assistant: Assistant
    caller_context: str = "direct_chat"
    upstream_bearer_token: Optional[str] = field(default=None, repr=False)
    deduplication_key: Optional[str] = None
    confirmation_id: Optional[int] = None
    trace_id: Optional[str] = None
    response_projections: Optional[dict[str, str]] = None


@dataclass(frozen=True)
class ExecutionResult:
    """Structured outcome of executing an imported OpenAPI operation."""

    ok: bool
    status: str
    http_status: Optional[int]
    error_code: str
    trace_id: str
    data: Any
    attempt_id: Optional[int]
    message: str


def _build_httpx_timeout() -> httpx.Timeout:
    raw = getattr(settings, "CHATBOT_UPSTREAM_TIMEOUT_SECONDS", (5.0, 15.0))
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        connect_t, read_t = float(raw[0]), float(raw[1])
        return httpx.Timeout(
            connect=connect_t, read=read_t, write=read_t, pool=connect_t
        )
    val = float(raw)
    return httpx.Timeout(val)


def _format_query_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _build_outbound_request(
    upstream_origin: str,
    private_http_mapping: dict[str, Any],
    arguments: dict[str, Any],
) -> tuple[str, str, list[tuple[str, str]], Any, Optional[str]]:
    """Build outbound method, URL, query params, and JSON body strictly from server-owned mapping."""
    origin = canonicalize_origin(upstream_origin)
    method = str(private_http_mapping["method"]).upper()
    path_template = str(private_http_mapping["path_template"])

    path_args = arguments.get("path") if isinstance(arguments.get("path"), dict) else {}
    resolved_path = path_template
    for param_meta in private_http_mapping.get("path_params", []):
        name = param_meta["name"]
        if name not in path_args:
            raise ValueError(f"Missing required path parameter '{name}'.")
        encoded_val = quote(_format_query_scalar(path_args[name]), safe="")
        resolved_path = resolved_path.replace(f"{{{name}}}", encoded_val)

    if _UNRESOLVED_TEMPLATE_RE.search(resolved_path):
        raise ValueError(f"Unresolved path template placeholder in '{resolved_path}'.")

    if not resolved_path.startswith("/"):
        resolved_path = f"/{resolved_path}"
    full_url = f"{origin}{resolved_path}"

    if canonicalize_origin(full_url) != origin:
        raise SsrfBlockedError(
            "Resolved outbound URL origin does not match approved integration origin.",
            policy=SsrfPolicy.OPERATION_EXEC,
        )

    query_args = (
        arguments.get("query") if isinstance(arguments.get("query"), dict) else {}
    )
    query_pairs: list[tuple[str, str]] = []
    for param_meta in private_http_mapping.get("query_params", []):
        name = param_meta["name"]
        if name not in query_args or query_args[name] is None:
            continue
        raw_val = query_args[name]
        is_array = bool(param_meta.get("is_array", False))
        explode = bool(param_meta.get("explode", True))
        if is_array and isinstance(raw_val, list):
            if explode:
                for item in raw_val:
                    query_pairs.append((name, _format_query_scalar(item)))
            else:
                joined = ",".join(_format_query_scalar(item) for item in raw_val)
                query_pairs.append((name, joined))
        else:
            query_pairs.append((name, _format_query_scalar(raw_val)))

    json_body = arguments.get("body") if "body" in arguments else None
    body_media_type = (
        private_http_mapping.get("body_media_type") or "application/json"
        if json_body is not None
        else None
    )

    return method, full_url, query_pairs, json_body, body_media_type


def _record_denied_attempt(
    *,
    context: ExecutionContext,
    integration,
    imported_operation,
    operation_key: str,
    arguments_digest: str,
    trace_id: str,
    status: str,
    error_code: str,
    outcome: dict[str, Any],
    secrets_to_strip: Iterable[str],
) -> OperationAttempt:
    return OperationAttempt.objects.create(
        workspace_id=context.workspace_id,
        actor=context.actor
        if getattr(context.actor, "is_authenticated", False)
        else None,
        integration=integration,
        imported_operation=imported_operation,
        operation_key=operation_key,
        arguments_digest=arguments_digest,
        deduplication_key=None,
        idempotency_key="",
        status=status,
        http_status=None,
        error_code=error_code,
        trace_id=trace_id,
        sanitized_outcome=sanitize_for_audit(outcome, secrets_to_strip),
        finished_at=timezone.now(),
    )


def _run_with_sqlite_lock_retry(fn: Callable[[], Any]) -> Any:
    for retry in range(_SQLITE_LOCK_MAX_RETRIES):
        try:
            return fn()
        except OperationalError as exc:
            if "locked" in str(exc).lower() and retry < _SQLITE_LOCK_MAX_RETRIES - 1:
                time.sleep(0.015 * (retry + 1))
                continue
            raise
    return fn()


def _claim_execution_attempt(
    *,
    context: ExecutionContext,
    integration,
    imported_operation,
    arguments_digest: str,
    idempotency_key: str,
    trace_id: str,
) -> tuple[Optional[OperationAttempt], Optional[OperationAttempt]]:
    """Atomically insert a CLAIMED OperationAttempt before any network call.

    Returns (claimed_attempt, None) on success, or (None, existing_attempt) on dedup collision.
    """
    for retry in range(_SQLITE_LOCK_MAX_RETRIES):
        try:
            with transaction.atomic():
                attempt = OperationAttempt.objects.create(
                    workspace_id=context.workspace_id,
                    actor=(
                        context.actor
                        if getattr(context.actor, "is_authenticated", False)
                        else None
                    ),
                    integration=integration,
                    imported_operation=imported_operation,
                    operation_key=imported_operation.operation_key,
                    arguments_digest=arguments_digest,
                    deduplication_key=context.deduplication_key,
                    idempotency_key=idempotency_key,
                    status=AttemptStatus.CLAIMED,
                    trace_id=trace_id,
                    sanitized_outcome={},
                )
            return attempt, None
        except IntegrityError:
            existing = None
            if context.deduplication_key is not None:
                existing = _run_with_sqlite_lock_retry(
                    lambda: OperationAttempt.objects.filter(
                        workspace_id=context.workspace_id,
                        deduplication_key=context.deduplication_key,
                    ).first()
                )
            return None, existing
        except OperationalError as exc:
            if "locked" in str(exc).lower() and retry < _SQLITE_LOCK_MAX_RETRIES - 1:
                time.sleep(0.015 * (retry + 1))
                continue
            raise
    return None, None


def _finalize_attempt(
    attempt: OperationAttempt,
    *,
    status: str,
    http_status: Optional[int],
    error_code: str,
    outcome: dict[str, Any],
    secrets_to_strip: Iterable[str],
) -> None:
    sanitized = sanitize_for_audit(outcome, secrets_to_strip)
    now = timezone.now()
    _run_with_sqlite_lock_retry(
        lambda: OperationAttempt.objects.filter(pk=attempt.pk).update(
            status=status,
            http_status=http_status,
            error_code=error_code,
            sanitized_outcome=sanitized,
            finished_at=now,
            updated_at=now,
        )
    )


def _lookup_active_grant(
    assistant_id: int,
    workspace_id: int,
    operation_key_or_id: str | int,
) -> Optional[OperationGrant]:
    def _query() -> Optional[OperationGrant]:
        assistant = (
            Assistant.objects.select_related("active_revision")
            .filter(pk=assistant_id, workspace_id=workspace_id)
            .first()
        )
        if assistant is None or assistant.active_revision_id is None:
            return None

        qs = OperationGrant.objects.select_related(
            "imported_operation",
            "imported_operation__revision",
            "imported_operation__revision__integration",
        ).filter(assistant_revision_id=assistant.active_revision_id)

        if isinstance(operation_key_or_id, int):
            return qs.filter(imported_operation_id=operation_key_or_id).first()

        key_str = str(operation_key_or_id)
        return qs.filter(
            Q(imported_operation__operation_key=key_str)
            | Q(imported_operation__public_name=key_str)
            | Q(imported_operation__operation_id=key_str)
        ).first()

    return _run_with_sqlite_lock_retry(_query)


def _apply_response_projections(
    parsed_body: Any,
    projections: Optional[dict[str, str]],
) -> Any:
    if not projections:
        return parsed_body
    projected: dict[str, Any] = {}
    for output_key, pointer in projections.items():
        try:
            projected[output_key] = resolve_json_pointer(parsed_body, pointer)
        except PointerResolutionError:
            projected[output_key] = None
    return projected


def execute_operation(
    context: ExecutionContext,
    *,
    operation_key_or_id: str | int,
    arguments: dict[str, Any],
    http_client: Optional[httpx.Client] = None,
    allowed_internal_origins: Optional[Iterable[str]] = None,
    resolver: Optional[Callable[..., list]] = None,
) -> ExecutionResult:
    """Execute a granted OpenAPI operation with SSRF guard, confirmation gate, claim dedup, and audit redaction."""
    trace_id = context.trace_id or uuid.uuid4().hex
    secrets_to_strip = (
        [context.upstream_bearer_token] if context.upstream_bearer_token else []
    )
    args_digest = compute_arguments_digest(arguments)

    grant = _lookup_active_grant(
        assistant_id=context.assistant.pk,
        workspace_id=context.workspace_id,
        operation_key_or_id=operation_key_or_id,
    )
    if grant is None:
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="OPERATION_NOT_GRANTED",
            trace_id=trace_id,
            data=None,
            attempt_id=None,
            message="Operation is not granted on the active assistant revision.",
        )

    imported_op = grant.imported_operation
    integration = imported_op.revision.integration

    if integration.workspace_id != context.workspace_id:
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="WORKSPACE_MISMATCH",
            trace_id=trace_id,
            data=None,
            attempt_id=None,
            message="Operation integration does not belong to the caller workspace.",
        )

    if not grant.is_enabled:
        attempt = _record_denied_attempt(
            context=context,
            integration=integration,
            imported_operation=imported_op,
            operation_key=imported_op.operation_key,
            arguments_digest=args_digest,
            trace_id=trace_id,
            status=AttemptStatus.DENIED,
            error_code="OPERATION_GRANT_REVOKED",
            outcome={"reason": "Operation grant has been revoked."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="OPERATION_GRANT_REVOKED",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Operation grant has been revoked.",
        )

    if imported_op.support_status != OperationSupportStatus.SUPPORTED:
        attempt = _record_denied_attempt(
            context=context,
            integration=integration,
            imported_operation=imported_op,
            operation_key=imported_op.operation_key,
            arguments_digest=args_digest,
            trace_id=trace_id,
            status=AttemptStatus.DENIED,
            error_code="OPERATION_UNSUPPORTED",
            outcome={"reason": imported_op.support_reason or "Unsupported operation."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="OPERATION_UNSUPPORTED",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Operation is not supported for execution.",
        )

    if (
        context.caller_context == "direct_chat"
        and grant.exposure_mode == OperationExposureMode.WORKFLOW_ONLY
    ):
        attempt = _record_denied_attempt(
            context=context,
            integration=integration,
            imported_operation=imported_op,
            operation_key=imported_op.operation_key,
            arguments_digest=args_digest,
            trace_id=trace_id,
            status=AttemptStatus.DENIED,
            error_code="WORKFLOW_ONLY_OPERATION",
            outcome={"reason": "Operation is restricted to workflow execution."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="WORKFLOW_ONLY_OPERATION",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Operation cannot be invoked directly from chat; use a workflow.",
        )

    descriptor = imported_op.to_tool_descriptor()
    validation_errors = validate_operation_arguments(descriptor, arguments)
    if validation_errors:
        attempt = _record_denied_attempt(
            context=context,
            integration=integration,
            imported_operation=imported_op,
            operation_key=imported_op.operation_key,
            arguments_digest=args_digest,
            trace_id=trace_id,
            status=AttemptStatus.DENIED,
            error_code="INVALID_ARGUMENTS",
            outcome={"errors": validation_errors},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code="INVALID_ARGUMENTS",
            trace_id=trace_id,
            data={"errors": sanitize_for_audit(validation_errors, secrets_to_strip)},
            attempt_id=attempt.id,
            message="Operation arguments failed schema validation.",
        )

    if grant.effective_require_confirmation:
        if context.confirmation_id is None:
            attempt = _record_denied_attempt(
                context=context,
                integration=integration,
                imported_operation=imported_op,
                operation_key=imported_op.operation_key,
                arguments_digest=args_digest,
                trace_id=trace_id,
                status=AttemptStatus.DENIED,
                error_code="CONFIRMATION_REQUIRED",
                outcome={"reason": "Explicit user confirmation is required."},
                secrets_to_strip=secrets_to_strip,
            )
            return ExecutionResult(
                ok=False,
                status=AttemptStatus.DENIED,
                http_status=None,
                error_code="CONFIRMATION_REQUIRED",
                trace_id=trace_id,
                data=None,
                attempt_id=attempt.id,
                message="Server-side user confirmation is required before executing this operation.",
            )

        actor_id = getattr(context.actor, "pk", None)
        try:
            consume_confirmation(
                confirmation_id=int(context.confirmation_id),
                workspace_id=context.workspace_id,
                actor_id=actor_id,
                operation_key=imported_op.operation_key,
                arguments=arguments,
            )
        except ConfirmationError as exc:
            attempt = _record_denied_attempt(
                context=context,
                integration=integration,
                imported_operation=imported_op,
                operation_key=imported_op.operation_key,
                arguments_digest=args_digest,
                trace_id=trace_id,
                status=AttemptStatus.DENIED,
                error_code=exc.error_code,
                outcome={"reason": exc.message},
                secrets_to_strip=secrets_to_strip,
            )
            return ExecutionResult(
                ok=False,
                status=AttemptStatus.DENIED,
                http_status=None,
                error_code=exc.error_code,
                trace_id=trace_id,
                data=None,
                attempt_id=attempt.id,
                message=exc.message,
            )

    if (
        integration.auth_mode == IntegrationAuthMode.USER_BEARER
        and not context.upstream_bearer_token
    ):
        attempt = _record_denied_attempt(
            context=context,
            integration=integration,
            imported_operation=imported_op,
            operation_key=imported_op.operation_key,
            arguments_digest=args_digest,
            trace_id=trace_id,
            status=AttemptStatus.REAUTH_REQUIRED,
            error_code="UPSTREAM_AUTH_REQUIRED",
            outcome={"reason": "Upstream bearer token is missing."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.REAUTH_REQUIRED,
            http_status=None,
            error_code="UPSTREAM_AUTH_REQUIRED",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream authentication is required.",
        )

    method = str(imported_op.private_http_mapping.get("method", "GET")).upper()
    is_mutation = method in _MUTATION_METHODS
    idempotency_key = (
        (context.deduplication_key or f"{trace_id}-{uuid.uuid4().hex[:12]}")[:128]
        if is_mutation
        else ""
    )

    attempt, existing_attempt = _claim_execution_attempt(
        context=context,
        integration=integration,
        imported_operation=imported_op,
        arguments_digest=args_digest,
        idempotency_key=idempotency_key,
        trace_id=trace_id,
    )
    if attempt is None:
        logger.info(
            "Duplicate operation execution blocked workspace=%s operation=%s trace_id=%s",
            context.workspace_id,
            imported_op.operation_key,
            trace_id,
        )
        return ExecutionResult(
            ok=False,
            status=(
                existing_attempt.status
                if existing_attempt is not None
                else AttemptStatus.CLAIMED
            ),
            http_status=(
                existing_attempt.http_status if existing_attempt is not None else None
            ),
            error_code="DUPLICATE_IN_FLIGHT",
            trace_id=(
                existing_attempt.trace_id if existing_attempt is not None else trace_id
            ),
            data=(
                existing_attempt.sanitized_outcome
                if existing_attempt is not None
                else None
            ),
            attempt_id=existing_attempt.id if existing_attempt is not None else None,
            message="Duplicate execution attempt blocked by atomic execution claim.",
        )

    # Build outbound request and enforce SSRF guard OUTSIDE any DB transaction.
    try:
        (
            method,
            full_url,
            query_pairs,
            json_body,
            body_media_type,
        ) = _build_outbound_request(
            integration.upstream_origin,
            imported_op.private_http_mapping,
            arguments,
        )
        validated_url = validate_outbound_url(
            full_url,
            SsrfPolicy.OPERATION_EXEC,
            allowed_internal_origins=allowed_internal_origins,
            resolver=resolver,
        )
    except (SsrfBlockedError, ValueError) as exc:
        err_code = getattr(exc, "error_code", "REQUEST_BUILD_ERROR")
        safe_msg = sanitize_for_audit(str(exc), secrets_to_strip)
        _finalize_attempt(
            attempt,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code=err_code,
            outcome={"reason": safe_msg},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.DENIED,
            http_status=None,
            error_code=err_code,
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message=safe_msg,
        )

    headers: dict[str, str] = {
        "Accept": "application/json",
        "X-Trace-Id": trace_id,
    }
    if body_media_type is not None:
        headers["Content-Type"] = body_media_type
    if (
        integration.auth_mode == IntegrationAuthMode.USER_BEARER
        and context.upstream_bearer_token
    ):
        headers["Authorization"] = f"Bearer {context.upstream_bearer_token}"
    if is_mutation and idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    max_response_bytes = int(
        getattr(settings, "CHATBOT_UPSTREAM_MAX_RESPONSE_BYTES", 2 * 1024 * 1024)
    )
    timeout = _build_httpx_timeout()
    owns_client = http_client is None
    client = (
        httpx.Client(follow_redirects=False, timeout=timeout)
        if owns_client
        else http_client
    )

    try:
        request_kwargs: dict[str, Any] = {
            "headers": headers,
            "params": query_pairs or None,
            "follow_redirects": False,
        }
        if json_body is not None:
            request_kwargs["json"] = json_body

        with client.stream(method, validated_url, **request_kwargs) as response:
            status_code = response.status_code
            chunks: list[bytes] = []
            total_bytes = 0
            for chunk in response.iter_bytes():
                total_bytes += len(chunk)
                if total_bytes > max_response_bytes:
                    _finalize_attempt(
                        attempt,
                        status=AttemptStatus.FAILED,
                        http_status=status_code,
                        error_code="RESPONSE_TOO_LARGE",
                        outcome={
                            "max_bytes": max_response_bytes,
                            "reason": "Upstream response exceeded configured byte limit.",
                        },
                        secrets_to_strip=secrets_to_strip,
                    )
                    logger.warning(
                        "Upstream response exceeded byte limit workspace=%s operation=%s trace_id=%s",
                        context.workspace_id,
                        imported_op.operation_key,
                        trace_id,
                    )
                    return ExecutionResult(
                        ok=False,
                        status=AttemptStatus.FAILED,
                        http_status=status_code,
                        error_code="RESPONSE_TOO_LARGE",
                        trace_id=trace_id,
                        data=None,
                        attempt_id=attempt.id,
                        message="Upstream response exceeded maximum allowed size.",
                    )
                chunks.append(chunk)
            raw_body = b"".join(chunks)
    except httpx.TimeoutException:
        if is_mutation:
            _finalize_attempt(
                attempt,
                status=AttemptStatus.UNKNOWN_OUTCOME,
                http_status=None,
                error_code="MUTATION_TIMEOUT_AMBIGUOUS",
                outcome={
                    "recoverable": True,
                    "idempotency_key": idempotency_key,
                    "reason": "Upstream mutation timed out; outcome is ambiguous.",
                },
                secrets_to_strip=secrets_to_strip,
            )
            logger.warning(
                "Upstream mutation timed out workspace=%s operation=%s trace_id=%s status=%s",
                context.workspace_id,
                imported_op.operation_key,
                trace_id,
                AttemptStatus.UNKNOWN_OUTCOME,
            )
            return ExecutionResult(
                ok=False,
                status=AttemptStatus.UNKNOWN_OUTCOME,
                http_status=None,
                error_code="MUTATION_TIMEOUT_AMBIGUOUS",
                trace_id=trace_id,
                data={"idempotency_key": idempotency_key, "recoverable": True},
                attempt_id=attempt.id,
                message="Upstream mutation timed out with an ambiguous outcome.",
            )

        _finalize_attempt(
            attempt,
            status=AttemptStatus.FAILED,
            http_status=None,
            error_code="UPSTREAM_TIMEOUT",
            outcome={"reason": "Upstream read operation timed out."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.FAILED,
            http_status=None,
            error_code="UPSTREAM_TIMEOUT",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream request timed out.",
        )
    except httpx.HTTPError as exc:
        safe_exc = sanitize_for_audit(str(exc), secrets_to_strip)
        final_status = (
            AttemptStatus.UNKNOWN_OUTCOME if is_mutation else AttemptStatus.FAILED
        )
        err_code = (
            "MUTATION_TRANSPORT_AMBIGUOUS"
            if is_mutation
            else "UPSTREAM_TRANSPORT_ERROR"
        )
        _finalize_attempt(
            attempt,
            status=final_status,
            http_status=None,
            error_code=err_code,
            outcome={"reason": safe_exc},
            secrets_to_strip=secrets_to_strip,
        )
        logger.warning(
            "Upstream transport error workspace=%s operation=%s trace_id=%s error_code=%s",
            context.workspace_id,
            imported_op.operation_key,
            trace_id,
            err_code,
        )
        return ExecutionResult(
            ok=False,
            status=final_status,
            http_status=None,
            error_code=err_code,
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream transport error occurred.",
        )
    finally:
        if owns_client:
            client.close()

    if 300 <= status_code < 400:
        _finalize_attempt(
            attempt,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="REDIRECT_NOT_ALLOWED",
            outcome={"reason": "Upstream redirects are disabled."},
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="REDIRECT_NOT_ALLOWED",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream redirects are disabled.",
        )

    if status_code in (401, 403):
        _finalize_attempt(
            attempt,
            status=AttemptStatus.REAUTH_REQUIRED,
            http_status=status_code,
            error_code="UPSTREAM_AUTH_REQUIRED",
            outcome={
                "http_status": status_code,
                "reason": "Upstream authentication failed.",
            },
            secrets_to_strip=secrets_to_strip,
        )
        logger.info(
            "Upstream reauth required workspace=%s operation=%s trace_id=%s http_status=%s",
            context.workspace_id,
            imported_op.operation_key,
            trace_id,
            status_code,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.REAUTH_REQUIRED,
            http_status=status_code,
            error_code="UPSTREAM_AUTH_REQUIRED",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream authentication failed; please re-authenticate.",
        )

    if status_code == 404:
        _finalize_attempt(
            attempt,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_NOT_FOUND",
            outcome={
                "http_status": status_code,
                "reason": "Upstream resource not found.",
            },
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_NOT_FOUND",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream resource was not found.",
        )

    if status_code in (400, 422):
        _finalize_attempt(
            attempt,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_VALIDATION_ERROR",
            outcome={
                "http_status": status_code,
                "reason": "Upstream rejected request validation.",
            },
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_VALIDATION_ERROR",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message="Upstream rejected the request parameters.",
        )

    if status_code < 200 or status_code >= 300:
        _finalize_attempt(
            attempt,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_HTTP_ERROR",
            outcome={
                "http_status": status_code,
                "reason": "Upstream returned an error status.",
            },
            secrets_to_strip=secrets_to_strip,
        )
        return ExecutionResult(
            ok=False,
            status=AttemptStatus.FAILED,
            http_status=status_code,
            error_code="UPSTREAM_HTTP_ERROR",
            trace_id=trace_id,
            data=None,
            attempt_id=attempt.id,
            message=f"Upstream returned HTTP {status_code}.",
        )

    # 2xx success path
    parsed_body: Any = {}
    if raw_body:
        try:
            parsed_body = httpx.Response(
                status_code=status_code, content=raw_body
            ).json()
        except ValueError:
            parsed_body = {
                "text": sanitize_for_audit(
                    raw_body.decode("utf-8", errors="replace")[:512],
                    secrets_to_strip,
                )
            }

    sanitized_body = sanitize_for_audit(parsed_body, secrets_to_strip)
    result_data = _apply_response_projections(
        sanitized_body,
        context.response_projections,
    )
    sanitized_result = sanitize_for_audit(result_data, secrets_to_strip)

    audit_summary: dict[str, Any] = {
        "http_status": status_code,
        "response_bytes": len(raw_body),
    }
    if context.response_projections and isinstance(sanitized_result, dict):
        audit_summary["projected_keys"] = sorted(sanitized_result.keys())
    elif isinstance(sanitized_result, dict):
        audit_summary["response_keys"] = sorted(sanitized_result.keys())[:20]

    _finalize_attempt(
        attempt,
        status=AttemptStatus.SUCCEEDED,
        http_status=status_code,
        error_code="",
        outcome=audit_summary,
        secrets_to_strip=secrets_to_strip,
    )
    logger.info(
        "Operation succeeded workspace=%s operation=%s trace_id=%s http_status=%s",
        context.workspace_id,
        imported_op.operation_key,
        trace_id,
        status_code,
    )
    return ExecutionResult(
        ok=True,
        status=AttemptStatus.SUCCEEDED,
        http_status=status_code,
        error_code="",
        trace_id=trace_id,
        data=sanitized_result,
        attempt_id=attempt.id,
        message="Operation executed successfully.",
    )
