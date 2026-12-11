"""Pure OpenAPI 3.0 & 3.1 importer package (zero Django imports)."""

from __future__ import annotations

from typing import Any

from chatbot_core.importer.diff import diff_spec_revisions
from chatbot_core.importer.swagger2_converter import convert_swagger2_to_openapi3
from chatbot_core.importer.swagger_html import (
    SwaggerExtractionResult,
    extract_swagger_ui_target,
)
from chatbot_core.importer.types import (
    DESCRIPTOR_FORMAT_VERSION,
    ImportInput,
    OperationDiffItem,
    SpecDepthLimitError,
    SpecDiff,
    SpecImportError,
    SpecParseResult,
    SpecSizeLimitError,
    SupportStatus,
    SwaggerExtractionError,
    ToolDescriptor,
    UnsupportedSpecVersionError,
)

__all__ = [
    "DESCRIPTOR_FORMAT_VERSION",
    "MAX_NESTING_DEPTH",
    "MAX_REF_DEPTH",
    "MAX_SPEC_BYTES",
    "ImportInput",
    "OperationDiffItem",
    "SpecDepthLimitError",
    "SpecDiff",
    "SpecImportError",
    "SpecParseResult",
    "SpecSizeLimitError",
    "SupportStatus",
    "SwaggerExtractionError",
    "SwaggerExtractionResult",
    "ToolDescriptor",
    "UnsupportedSpecVersionError",
    "convert_swagger2_to_openapi3",
    "diff_spec_revisions",
    "extract_swagger_ui_target",
    "parse_openapi_spec",
    "validate_operation_arguments",
]

_LAZY_PARSER_EXPORTS = frozenset(
    {
        "MAX_NESTING_DEPTH",
        "MAX_REF_DEPTH",
        "MAX_SPEC_BYTES",
        "parse_openapi_spec",
        "validate_operation_arguments",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_PARSER_EXPORTS:
        from chatbot_core.importer import parser

        return getattr(parser, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
