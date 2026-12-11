"""Typed domain models and exceptions for the OpenAPI importer."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

DESCRIPTOR_FORMAT_VERSION = "1.0"


class SupportStatus(str, Enum):
    """Indicates whether an imported OpenAPI operation can be executed."""

    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"


class SpecImportError(Exception):
    """Base exception for OpenAPI specification import failures."""


class UnsupportedSpecVersionError(SpecImportError):
    """Raised when a specification uses an unsupported version such as Swagger 2.0."""


class SpecSizeLimitError(SpecImportError):
    """Raised when an input specification exceeds the configured byte limit."""


class SpecDepthLimitError(SpecImportError):
    """Raised when an input specification exceeds the maximum nesting depth."""


class SwaggerExtractionError(SpecImportError):
    """Raised when a Swagger UI HTML page cannot yield a usable OpenAPI target."""


@dataclass(frozen=True)
class ImportInput:
    """Raw input provided to the OpenAPI importer."""

    content: str | bytes
    source_type: str = "json"
    source_url: Optional[str] = None
    source_base_url: Optional[str] = None
    convert_swagger2: bool = False


@dataclass(frozen=True)
class ToolDescriptor:
    """Canonical representation of a single imported OpenAPI operation."""

    operation_key: str
    operation_id: Optional[str]
    public_name: str
    summary: str
    description: str
    argument_schema: dict[str, Any]
    private_http_mapping: dict[str, Any]
    support_status: SupportStatus
    support_reason: Optional[str] = None
    format_version: str = DESCRIPTOR_FORMAT_VERSION

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-serializable dictionary."""
        return {
            "argument_schema": self.argument_schema,
            "description": self.description,
            "format_version": self.format_version,
            "operation_id": self.operation_id,
            "operation_key": self.operation_key,
            "private_http_mapping": self.private_http_mapping,
            "public_name": self.public_name,
            "summary": self.summary,
            "support_reason": self.support_reason,
            "support_status": self.support_status.value,
        }

    def to_json(self) -> str:
        """Return canonical formatted JSON for this descriptor."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)


@dataclass(frozen=True)
class SpecParseResult:
    """Output of parsing and normalizing an OpenAPI 3.0 or 3.1 specification."""

    openapi_version: str
    sha256_digest: str
    normalized_spec: dict[str, Any]
    operations: list[ToolDescriptor]
    summary: dict[str, Any]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return deterministic canonical output suitable for golden snapshots."""
        return {
            "format_version": DESCRIPTOR_FORMAT_VERSION,
            "openapi_version": self.openapi_version,
            "operations": [op.to_dict() for op in self.operations],
            "sha256_digest": self.sha256_digest,
            "summary": self.summary,
            "warnings": list(self.warnings),
        }

    def to_json(self) -> str:
        """Return deterministic formatted JSON."""
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)


@dataclass(frozen=True)
class OperationDiffItem:
    """Single operation change detected between two specification revisions."""

    operation_key: str
    change_type: str
    is_breaking: bool
    reasons: list[str] = field(default_factory=list)
    previous_public_name: Optional[str] = None
    new_public_name: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic dictionary representation."""
        return {
            "change_type": self.change_type,
            "is_breaking": self.is_breaking,
            "new_public_name": self.new_public_name,
            "operation_key": self.operation_key,
            "previous_public_name": self.previous_public_name,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class SpecDiff:
    """Revision diff between a previous and a new set of tool descriptors."""

    added: list[OperationDiffItem] = field(default_factory=list)
    changed: list[OperationDiffItem] = field(default_factory=list)
    removed: list[OperationDiffItem] = field(default_factory=list)
    unsupported: list[OperationDiffItem] = field(default_factory=list)
    breaking_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic dictionary representation."""
        return {
            "added": [item.to_dict() for item in self.added],
            "breaking_keys": list(self.breaking_keys),
            "changed": [item.to_dict() for item in self.changed],
            "removed": [item.to_dict() for item in self.removed],
            "unsupported": [item.to_dict() for item in self.unsupported],
        }
