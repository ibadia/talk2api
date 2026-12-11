"""Services for importing, deduplicating, diffing, and activating OpenAPI spec revisions."""

from __future__ import annotations

import json
from typing import Callable, Iterable, Optional

import httpx
from django.conf import settings
from django.db import transaction

from apps.integrations.models import (
    ApiIntegration,
    ImportedOperation,
    SpecRevision,
    SpecSourceType,
)
from apps.integrations.services.ssrf_guard import (
    SsrfBlockedError,
    SsrfPolicy,
    sanitize_source_locator,
    validate_outbound_url,
)
from chatbot_core.importer.diff import diff_spec_revisions
from chatbot_core.importer.parser import MAX_SPEC_BYTES, parse_openapi_spec
from chatbot_core.importer.swagger_html import extract_swagger_ui_target
from chatbot_core.importer.types import (
    ImportInput,
    SpecDiff,
    SpecImportError,
    SpecSizeLimitError,
    SwaggerExtractionError,
)


class IntegrationImportError(Exception):
    """Domain error raised during OpenAPI spec import or activation."""

    def __init__(self, message: str, *, error_code: str = "SPEC_IMPORT_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


def _build_httpx_timeout(
    setting_name: str, default: tuple[float, float]
) -> httpx.Timeout:
    raw = getattr(settings, setting_name, default)
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        connect_t, read_t = float(raw[0]), float(raw[1])
        return httpx.Timeout(
            connect=connect_t, read=read_t, write=read_t, pool=connect_t
        )
    val = float(raw)
    return httpx.Timeout(val)


def _looks_like_html(raw_bytes: bytes, content_type: str) -> bool:
    if "html" in (content_type or "").lower():
        return True
    prefix = raw_bytes[:512].lstrip().lower()
    return (
        prefix.startswith(b"<!doctype html")
        or prefix.startswith(b"<html")
        or b"swaggeruibundle" in prefix
    )


def _fetch_remote_document(
    url: str,
    *,
    http_client: Optional[httpx.Client] = None,
    allowed_internal_origins: Optional[Iterable[str]] = None,
    resolver: Optional[Callable[..., list]] = None,
) -> tuple[bytes, str]:
    """Fetch a remote OpenAPI or Swagger HTML document under SsrfPolicy.SPEC_FETCH."""
    try:
        validated_url = validate_outbound_url(
            url,
            SsrfPolicy.SPEC_FETCH,
            allowed_internal_origins=allowed_internal_origins,
            resolver=resolver,
        )
    except SsrfBlockedError as exc:
        raise IntegrationImportError(exc.message, error_code=exc.error_code) from exc

    timeout = _build_httpx_timeout("CHATBOT_SPEC_FETCH_TIMEOUT_SECONDS", (5.0, 10.0))
    owns_client = http_client is None
    client = (
        httpx.Client(follow_redirects=False, timeout=timeout)
        if owns_client
        else http_client
    )

    try:
        with client.stream(
            "GET",
            validated_url,
            follow_redirects=False,
        ) as response:
            status_code = response.status_code
            if 300 <= status_code < 400:
                raise IntegrationImportError(
                    "Redirects are disabled for remote OpenAPI specification fetches.",
                    error_code="REDIRECT_NOT_ALLOWED",
                )
            if status_code < 200 or status_code >= 300:
                raise IntegrationImportError(
                    f"Remote specification fetch failed with HTTP {status_code}.",
                    error_code="SPEC_FETCH_FAILED",
                )

            chunks: list[bytes] = []
            total_bytes = 0
            for chunk in response.iter_bytes():
                total_bytes += len(chunk)
                if total_bytes > MAX_SPEC_BYTES:
                    raise IntegrationImportError(
                        f"Remote specification exceeds maximum allowed size of {MAX_SPEC_BYTES} bytes.",
                        error_code="SPEC_SIZE_LIMIT",
                    )
                chunks.append(chunk)

            content_type = response.headers.get("content-type", "")
            return b"".join(chunks), content_type
    except IntegrationImportError:
        raise
    except httpx.TimeoutException as exc:
        raise IntegrationImportError(
            "Timed out fetching remote OpenAPI specification.",
            error_code="SPEC_FETCH_TIMEOUT",
        ) from exc
    except httpx.HTTPError as exc:
        raise IntegrationImportError(
            f"HTTP error fetching remote OpenAPI specification: {exc}",
            error_code="SPEC_FETCH_ERROR",
        ) from exc
    finally:
        if owns_client:
            client.close()


def _descriptors_for_revision(revision: Optional[SpecRevision]) -> list:
    if revision is None:
        return []
    return [op.to_tool_descriptor() for op in revision.operations.all()]


def import_spec_for_integration(
    integration: ApiIntegration,
    *,
    actor,
    source_type: str,
    content: str | bytes | None = None,
    source_url: Optional[str] = None,
    source_base_url: Optional[str] = None,
    http_client: Optional[httpx.Client] = None,
    activate: bool = False,
    convert_swagger2: bool = True,
    allowed_internal_origins: Optional[Iterable[str]] = None,
    resolver: Optional[Callable[..., list]] = None,
) -> tuple[SpecRevision, SpecDiff, bool]:
    """Import an OpenAPI 3.0/3.1 spec (JSON, YAML, Swagger HTML, or URL), deduplicate by SHA-256, and compute diff."""
    normalized_source = (source_type or "").strip().lower()
    if normalized_source not in SpecSourceType.values:
        raise IntegrationImportError(
            f"Unsupported source_type '{source_type}'. Expected one of {SpecSourceType.values}.",
            error_code="INVALID_SOURCE_TYPE",
        )

    sanitized_locator = sanitize_source_locator(source_url or source_base_url)
    parse_content: str | bytes
    parse_source_type: str

    if normalized_source == SpecSourceType.URL:
        if not source_url or not source_url.strip():
            raise IntegrationImportError(
                "source_url is required when source_type is 'url'.",
                error_code="MISSING_SOURCE_URL",
            )
        raw_bytes, content_type = _fetch_remote_document(
            source_url,
            http_client=http_client,
            allowed_internal_origins=allowed_internal_origins,
            resolver=resolver,
        )
        if _looks_like_html(raw_bytes, content_type):
            try:
                extraction = extract_swagger_ui_target(
                    raw_bytes,
                    source_url=source_url,
                    source_base_url=source_base_url or source_url,
                )
            except SwaggerExtractionError as exc:
                raise IntegrationImportError(
                    str(exc),
                    error_code="SWAGGER_EXTRACTION_ERROR",
                ) from exc
            if extraction.inline_spec is not None:
                parse_content = json.dumps(extraction.inline_spec)
                parse_source_type = SpecSourceType.JSON
            else:
                assert extraction.spec_url is not None
                sanitized_locator = sanitize_source_locator(extraction.spec_url)
                fetched_spec, _ = _fetch_remote_document(
                    extraction.spec_url,
                    http_client=http_client,
                    allowed_internal_origins=allowed_internal_origins,
                    resolver=resolver,
                )
                parse_content = fetched_spec
                parse_source_type = SpecSourceType.URL
        else:
            parse_content = raw_bytes
            parse_source_type = SpecSourceType.URL

    elif normalized_source == SpecSourceType.SWAGGER_HTML:
        if content is None or (isinstance(content, (str, bytes)) and not content):
            raise IntegrationImportError(
                "content is required when source_type is 'swagger_html'.",
                error_code="MISSING_CONTENT",
            )
        try:
            extraction = extract_swagger_ui_target(
                content,
                source_url=source_url,
                source_base_url=source_base_url,
            )
        except SwaggerExtractionError as exc:
            raise IntegrationImportError(
                str(exc),
                error_code="SWAGGER_EXTRACTION_ERROR",
            ) from exc

        if extraction.inline_spec is not None:
            parse_content = json.dumps(extraction.inline_spec)
            parse_source_type = SpecSourceType.JSON
        else:
            assert extraction.spec_url is not None
            sanitized_locator = sanitize_source_locator(extraction.spec_url)
            fetched_spec, _ = _fetch_remote_document(
                extraction.spec_url,
                http_client=http_client,
                allowed_internal_origins=allowed_internal_origins,
                resolver=resolver,
            )
            parse_content = fetched_spec
            parse_source_type = SpecSourceType.URL
    else:
        if content is None or (isinstance(content, (str, bytes)) and not content):
            raise IntegrationImportError(
                f"content is required when source_type is '{normalized_source}'.",
                error_code="MISSING_CONTENT",
            )
        parse_content = content
        parse_source_type = normalized_source

    try:
        parse_result = parse_openapi_spec(
            ImportInput(
                content=parse_content,
                source_type=parse_source_type,
                source_url=source_url,
                source_base_url=source_base_url,
                convert_swagger2=convert_swagger2,
            )
        )
    except SpecSizeLimitError as exc:
        raise IntegrationImportError(str(exc), error_code="SPEC_SIZE_LIMIT") from exc
    except SpecImportError as exc:
        raise IntegrationImportError(str(exc), error_code="SPEC_PARSE_ERROR") from exc

    previous_revision = integration.active_spec_revision
    previous_descriptors = _descriptors_for_revision(previous_revision)
    spec_diff = diff_spec_revisions(previous_descriptors, parse_result.operations)

    with transaction.atomic():
        existing_revision = SpecRevision.objects.filter(
            integration=integration,
            sha256_digest=parse_result.sha256_digest,
        ).first()

        if existing_revision is not None:
            spec_revision = existing_revision
            created = False
        else:
            summary_payload = dict(parse_result.summary)
            summary_payload["warnings"] = list(parse_result.warnings)
            spec_revision = SpecRevision.objects.create(
                integration=integration,
                source_type=normalized_source,
                sanitized_source_locator=sanitized_locator,
                openapi_version=parse_result.openapi_version,
                sha256_digest=parse_result.sha256_digest,
                normalized_spec=parse_result.normalized_spec,
                import_summary=summary_payload,
                created_by=actor if getattr(actor, "is_authenticated", False) else None,
            )
            ImportedOperation.objects.bulk_create(
                [
                    ImportedOperation(
                        revision=spec_revision,
                        format_version=descriptor.format_version,
                        operation_key=descriptor.operation_key,
                        operation_id=descriptor.operation_id or "",
                        public_name=descriptor.public_name,
                        summary=descriptor.summary,
                        description=descriptor.description,
                        argument_schema=descriptor.argument_schema,
                        private_http_mapping=descriptor.private_http_mapping,
                        support_status=descriptor.support_status.value,
                        support_reason=descriptor.support_reason or "",
                    )
                    for descriptor in parse_result.operations
                ]
            )
            created = True

        metadata = dict(integration.import_metadata or {})
        metadata["last_diff"] = spec_diff.to_dict()
        metadata["last_imported_revision_id"] = spec_revision.id
        integration.import_metadata = metadata
        update_fields = ["import_metadata", "updated_at"]

        if activate:
            integration.active_spec_revision = spec_revision
            update_fields.append("active_spec_revision")

        integration.save(update_fields=update_fields)

    return spec_revision, spec_diff, created


def activate_spec_revision(
    integration: ApiIntegration,
    spec_revision: SpecRevision,
) -> SpecDiff:
    """Activate a persisted SpecRevision on its owning ApiIntegration and return the diff."""
    if spec_revision.integration_id != integration.id:
        raise IntegrationImportError(
            "SpecRevision does not belong to the target ApiIntegration.",
            error_code="REVISION_MISMATCH",
        )

    previous_descriptors = _descriptors_for_revision(integration.active_spec_revision)
    new_descriptors = _descriptors_for_revision(spec_revision)
    spec_diff = diff_spec_revisions(previous_descriptors, new_descriptors)

    with transaction.atomic():
        metadata = dict(integration.import_metadata or {})
        metadata["last_diff"] = spec_diff.to_dict()
        integration.import_metadata = metadata
        integration.active_spec_revision = spec_revision
        integration.save(
            update_fields=["active_spec_revision", "import_metadata", "updated_at"]
        )

    return spec_diff
