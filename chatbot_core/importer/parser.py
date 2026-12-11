"""Framework-free OpenAPI 3.0 and 3.1 parser, normalizer, and argument validator."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Optional

import yaml

from chatbot_core.importer.swagger2_converter import convert_swagger2_to_openapi3
from chatbot_core.importer.swagger_html import extract_swagger_ui_target
from chatbot_core.importer.types import (
    DESCRIPTOR_FORMAT_VERSION,
    ImportInput,
    SpecDepthLimitError,
    SpecImportError,
    SpecParseResult,
    SpecSizeLimitError,
    SupportStatus,
    SwaggerExtractionError,
    ToolDescriptor,
    UnsupportedSpecVersionError,
)

MAX_SPEC_BYTES = 2 * 1024 * 1024
MAX_NESTING_DEPTH = 32
MAX_REF_DEPTH = 32

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
DEFAULT_AUTH_HEADER_NAMES = frozenset(
    {"authorization", "proxy-authorization", "x-api-key"}
)
SCALAR_SCHEMA_TYPES = frozenset({"string", "integer", "number", "boolean"})
SUPPORTED_QUERY_STYLES = frozenset({"form"})
SUPPORTED_PATH_STYLES = frozenset({"simple"})
MAX_PUBLIC_NAME_LENGTH = 64

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class _UnsupportedOperationError(Exception):
    """Internal signal that a single operation cannot be safely supported."""


def _check_nesting_depth(node: Any, max_depth: int = MAX_NESTING_DEPTH) -> None:
    """Iteratively verify document nesting depth does not exceed max_depth."""
    stack: list[tuple[Any, int]] = [(node, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            raise SpecDepthLimitError(
                f"Specification nesting depth exceeds maximum allowed depth of {max_depth}."
            )
        if isinstance(current, dict):
            for value in current.values():
                if isinstance(value, (dict, list)):
                    stack.append((value, depth + 1))
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, (dict, list)):
                    stack.append((item, depth + 1))


def _load_raw_document(import_input: ImportInput) -> dict[str, Any]:
    """Decode and safely parse raw JSON, YAML, or Swagger UI HTML input."""
    raw_content = import_input.content
    if isinstance(raw_content, bytes):
        raw_bytes = raw_content
        text = raw_content.decode("utf-8")
    elif isinstance(raw_content, str):
        text = raw_content
        raw_bytes = raw_content.encode("utf-8")
    else:
        raise SpecImportError("Import content must be str or bytes.")

    if len(raw_bytes) > MAX_SPEC_BYTES:
        raise SpecSizeLimitError(
            f"Specification size ({len(raw_bytes)} bytes) exceeds limit of {MAX_SPEC_BYTES} bytes."
        )

    source_type = (import_input.source_type or "json").strip().lower()

    if source_type == "swagger_html":
        extraction = extract_swagger_ui_target(
            text,
            source_url=import_input.source_url,
            source_base_url=import_input.source_base_url,
        )
        if extraction.inline_spec is not None:
            return extraction.inline_spec
        raise SwaggerExtractionError(
            f"Swagger UI HTML references external spec URL '{extraction.spec_url}'. "
            "Fetch that document and import it as JSON or YAML."
        )

    if source_type == "json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SpecImportError(f"Invalid JSON specification: {exc}") from exc
    elif source_type in ("yaml", "yml", "url"):
        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = _load_yaml_text(text)
        else:
            parsed = _load_yaml_text(text)
    else:
        raise SpecImportError(
            f"Unsupported import source_type '{import_input.source_type}'."
        )

    if not isinstance(parsed, dict):
        raise SpecImportError("OpenAPI specification root must be a JSON/YAML object.")

    return parsed


def _load_yaml_text(text: str) -> Any:
    """Parse YAML using CSafeLoader when available, falling back to SafeLoader."""
    try:
        return yaml.load(text, Loader=_YAML_LOADER)
    except yaml.YAMLError as exc:
        raise SpecImportError(f"Invalid YAML specification: {exc}") from exc


def _validate_openapi_version(doc: dict[str, Any]) -> str:
    """Accept OpenAPI 3.0.x and 3.1.x and reject Swagger 2.0 or unknown versions."""
    if "swagger" in doc:
        swagger_ver = str(doc.get("swagger", ""))
        raise UnsupportedSpecVersionError(
            f"Swagger {swagger_ver} specifications are not supported. "
            "Convert the document to OpenAPI 3.0 or 3.1 before importing."
        )

    openapi_ver = doc.get("openapi")
    if not isinstance(openapi_ver, str) or not openapi_ver.strip():
        raise UnsupportedSpecVersionError(
            "Missing or invalid 'openapi' version field. OpenAPI 3.0.x or 3.1.x is required."
        )

    cleaned = openapi_ver.strip()
    if not (
        cleaned.startswith("3.0.")
        or cleaned.startswith("3.1.")
        or cleaned in ("3.0", "3.1")
    ):
        raise UnsupportedSpecVersionError(
            f"Unsupported OpenAPI version '{cleaned}'. Only OpenAPI 3.0.x and 3.1.x are supported."
        )

    return cleaned


def _resolve_local_pointer(root_doc: dict[str, Any], ref: str) -> Any:
    """Resolve an internal JSON Pointer reference like '#/components/schemas/Pet'."""
    if not ref.startswith("#/"):
        raise _UnsupportedOperationError(
            f"External or non-local $ref is not supported: '{ref}'."
        )

    tokens = ref[2:].split("/")
    current: Any = root_doc
    for raw_token in tokens:
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit():
            idx = int(token)
            if 0 <= idx < len(current):
                current = current[idx]
            else:
                raise _UnsupportedOperationError(f"Unresolvable local $ref: '{ref}'.")
        else:
            raise _UnsupportedOperationError(f"Unresolvable local $ref: '{ref}'.")

    return current


def _resolve_refs(
    node: Any,
    root_doc: dict[str, Any],
    *,
    ref_stack: tuple[str, ...] = (),
    depth: int = 0,
) -> Any:
    """Recursively resolve local JSON Pointer $refs with cycle and depth detection."""
    if depth > MAX_REF_DEPTH:
        raise _UnsupportedOperationError(
            f"Schema reference resolution exceeded maximum depth of {MAX_REF_DEPTH}."
        )

    if isinstance(node, list):
        return [
            _resolve_refs(item, root_doc, ref_stack=ref_stack, depth=depth)
            for item in node
        ]

    if not isinstance(node, dict):
        return node

    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str):
            raise _UnsupportedOperationError("Invalid non-string $ref value.")
        if not ref.startswith("#/"):
            raise _UnsupportedOperationError(
                f"External or non-local $ref is not supported: '{ref}'."
            )
        if ref in ref_stack:
            raise _UnsupportedOperationError(
                f"Recursive $ref cycle detected at '{ref}'."
            )

        target = _resolve_local_pointer(root_doc, ref)
        resolved_target = _resolve_refs(
            copy.deepcopy(target),
            root_doc,
            ref_stack=ref_stack + (ref,),
            depth=depth + 1,
        )

        # OpenAPI 3.1 allows sibling keywords alongside $ref (e.g., description/summary).
        siblings = {k: v for k, v in node.items() if k != "$ref"}
        if siblings and isinstance(resolved_target, dict):
            resolved_siblings = {
                k: _resolve_refs(v, root_doc, ref_stack=ref_stack, depth=depth)
                for k, v in siblings.items()
            }
            merged = dict(resolved_target)
            merged.update(resolved_siblings)
            return merged

        return resolved_target

    return {
        key: _resolve_refs(value, root_doc, ref_stack=ref_stack, depth=depth)
        for key, value in node.items()
    }


def _collect_auth_parameters(doc: dict[str, Any]) -> set[tuple[str, str]]:
    """Collect (location, lower_name) pairs declared by components.securitySchemes."""
    auth_params: set[tuple[str, str]] = {
        ("header", header_name) for header_name in DEFAULT_AUTH_HEADER_NAMES
    }
    components = doc.get("components")
    if not isinstance(components, dict):
        return auth_params

    security_schemes = components.get("securitySchemes")
    if not isinstance(security_schemes, dict):
        return auth_params

    for scheme in security_schemes.values():
        if not isinstance(scheme, dict):
            continue
        if scheme.get("type") == "apiKey":
            location = str(scheme.get("in", "")).strip().lower()
            name = str(scheme.get("name", "")).strip().lower()
            if location in ("header", "query", "cookie") and name:
                auth_params.add((location, name))

    return auth_params


def _normalize_schema(schema: Any) -> dict[str, Any]:
    """Normalize an OpenAPI 3.0 or 3.1 schema into a deterministic JSON schema."""
    if not isinstance(schema, dict):
        return {}

    normalized: dict[str, Any] = {}

    raw_type = schema.get("type")
    is_nullable = bool(schema.get("nullable", False))

    if isinstance(raw_type, list):
        cleaned_types = sorted(
            {str(t) for t in raw_type if isinstance(t, str)},
            key=lambda item: (item == "null", item),
        )
        if is_nullable and "null" not in cleaned_types:
            cleaned_types.append("null")
        normalized["type"] = (
            cleaned_types[0] if len(cleaned_types) == 1 else cleaned_types
        )
    elif isinstance(raw_type, str):
        if is_nullable and raw_type != "null":
            normalized["type"] = [raw_type, "null"]
        else:
            normalized["type"] = raw_type
    elif is_nullable:
        normalized["nullable"] = True

    if schema.get("format") == "binary":
        raise _UnsupportedOperationError(
            "Binary schema payloads (format: binary) are not supported."
        )

    for keyword in (
        "title",
        "description",
        "format",
        "default",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minLength",
        "maxLength",
        "pattern",
        "minItems",
        "maxItems",
        "uniqueItems",
    ):
        if keyword in schema:
            normalized[keyword] = schema[keyword]

    if "enum" in schema and isinstance(schema["enum"], list):
        normalized["enum"] = list(schema["enum"])

    if "items" in schema and isinstance(schema["items"], dict):
        normalized["items"] = _normalize_schema(schema["items"])

    if "properties" in schema and isinstance(schema["properties"], dict):
        props: dict[str, Any] = {}
        for prop_name in sorted(schema["properties"].keys()):
            props[prop_name] = _normalize_schema(schema["properties"][prop_name])
        normalized["properties"] = props

    if "required" in schema and isinstance(schema["required"], list):
        normalized["required"] = sorted(
            {str(item) for item in schema["required"] if isinstance(item, str)}
        )

    if "additionalProperties" in schema:
        add_props = schema["additionalProperties"]
        if isinstance(add_props, bool):
            normalized["additionalProperties"] = add_props
        elif isinstance(add_props, dict):
            normalized["additionalProperties"] = _normalize_schema(add_props)

    for combiner in ("allOf", "anyOf", "oneOf"):
        if combiner in schema and isinstance(schema[combiner], list):
            normalized[combiner] = [_normalize_schema(sub) for sub in schema[combiner]]

    return normalized


def _primary_types(schema: dict[str, Any]) -> set[str]:
    """Return non-null JSON Schema types declared on a normalized schema."""
    raw_type = schema.get("type")
    if isinstance(raw_type, str):
        return {raw_type} - {"null"}
    if isinstance(raw_type, list):
        return {t for t in raw_type if isinstance(t, str) and t != "null"}
    return set()


def _sanitize_public_name(raw_name: str, fallback: str) -> str:
    """Convert an operationId or method+path into a clean snake_case identifier."""
    candidate = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", raw_name.strip())
    candidate = _NON_ALNUM_RE.sub("_", candidate.lower()).strip("_")
    if not candidate:
        candidate = _NON_ALNUM_RE.sub("_", fallback.lower()).strip("_") or "operation"
    if candidate[0].isdigit():
        candidate = f"op_{candidate}"
    return candidate[:MAX_PUBLIC_NAME_LENGTH]


def _assign_unique_public_name(base_name: str, used_names: set[str]) -> str:
    """Resolve naming collisions deterministically with _2, _3 suffixes."""
    if base_name not in used_names:
        used_names.add(base_name)
        return base_name

    counter = 2
    while True:
        suffix = f"_{counter}"
        trimmed = base_name[: MAX_PUBLIC_NAME_LENGTH - len(suffix)].rstrip("_")
        candidate = f"{trimmed}{suffix}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        counter += 1


def _extract_json_media_type(content: dict[str, Any]) -> Optional[str]:
    """Return 'application/json' or an application/*+json media type if present."""
    lowered_map = {k.lower(): k for k in content.keys()}
    if "application/json" in lowered_map:
        return lowered_map["application/json"]
    for lower_key in sorted(lowered_map.keys()):
        if lower_key.startswith("application/") and lower_key.endswith("+json"):
            return lowered_map[lower_key]
    return None


def _build_operation_descriptor(
    *,
    method: str,
    path: str,
    path_item: dict[str, Any],
    operation_obj: dict[str, Any],
    root_doc: dict[str, Any],
    auth_params: set[tuple[str, str]],
    used_names: set[str],
    warnings: list[str],
) -> ToolDescriptor:
    """Normalize a single OpenAPI operation into a ToolDescriptor."""
    operation_key = f"{method.upper()} {path}"
    raw_operation_id = operation_obj.get("operationId")
    operation_id = (
        raw_operation_id.strip()
        if isinstance(raw_operation_id, str) and raw_operation_id.strip()
        else None
    )
    fallback_name = f"{method.lower()}_{path}"
    base_name = _sanitize_public_name(operation_id or fallback_name, fallback_name)
    public_name = _assign_unique_public_name(base_name, used_names)

    summary = str(operation_obj.get("summary") or "").strip()
    description = str(operation_obj.get("description") or "").strip()

    empty_mapping = {
        "body_media_type": None,
        "body_required": False,
        "method": method.upper(),
        "path_params": [],
        "path_template": path,
        "query_params": [],
    }
    empty_schema = {
        "additionalProperties": False,
        "properties": {},
        "required": [],
        "type": "object",
    }

    try:
        # Merge path-level and operation-level parameters with operation precedence.
        merged_params: dict[tuple[str, str], dict[str, Any]] = {}
        for raw_param_list in (
            path_item.get("parameters") or [],
            operation_obj.get("parameters") or [],
        ):
            if not isinstance(raw_param_list, list):
                continue
            for raw_param in raw_param_list:
                resolved_param = _resolve_refs(raw_param, root_doc)
                if not isinstance(resolved_param, dict):
                    continue
                param_in = str(resolved_param.get("in") or "").strip().lower()
                param_name = str(resolved_param.get("name") or "").strip()
                if not param_in or not param_name:
                    continue
                merged_params[(param_in, param_name)] = resolved_param

        path_properties: dict[str, Any] = {}
        path_required: list[str] = []
        path_param_mappings: list[dict[str, Any]] = []

        query_properties: dict[str, Any] = {}
        query_required: list[str] = []
        query_param_mappings: list[dict[str, Any]] = []

        for (param_in, param_name), param in sorted(
            merged_params.items(), key=lambda item: (item[0][0], item[0][1])
        ):
            if (param_in, param_name.lower()) in auth_params:
                continue

            is_required = bool(param.get("required", False))
            if param_in == "path":
                is_required = True
                style = str(param.get("style") or "simple")
                explode = bool(param.get("explode", False))
                if style not in SUPPORTED_PATH_STYLES:
                    raise _UnsupportedOperationError(
                        f"Unsupported path parameter serialization style '{style}' for '{param_name}'."
                    )
                if "content" in param and "schema" not in param:
                    raise _UnsupportedOperationError(
                        f"Unsupported content-encoded path parameter '{param_name}'."
                    )
                param_schema = _normalize_schema(
                    param.get("schema") or {"type": "string"}
                )
                types = _primary_types(param_schema)
                if types and not types.issubset(SCALAR_SCHEMA_TYPES):
                    raise _UnsupportedOperationError(
                        f"Non-scalar path parameter '{param_name}' is not supported."
                    )
                if param.get("description") and "description" not in param_schema:
                    param_schema["description"] = str(param["description"]).strip()
                path_properties[param_name] = param_schema
                path_required.append(param_name)
                path_param_mappings.append(
                    {
                        "explode": explode,
                        "name": param_name,
                        "required": True,
                        "style": style,
                    }
                )
            elif param_in == "query":
                style = str(param.get("style") or "form")
                explode = bool(param.get("explode", True if style == "form" else False))
                if style not in SUPPORTED_QUERY_STYLES:
                    if is_required:
                        raise _UnsupportedOperationError(
                            f"Unsupported required query parameter serialization style '{style}' for '{param_name}'."
                        )
                    warnings.append(
                        f"{operation_key}: omitted optional query parameter '{param_name}' with unsupported style '{style}'."
                    )
                    continue
                if "content" in param and "schema" not in param:
                    if is_required:
                        raise _UnsupportedOperationError(
                            f"Unsupported content-encoded required query parameter '{param_name}'."
                        )
                    warnings.append(
                        f"{operation_key}: omitted optional content-encoded query parameter '{param_name}'."
                    )
                    continue

                param_schema = _normalize_schema(
                    param.get("schema") or {"type": "string"}
                )
                types = _primary_types(param_schema)
                is_array = "array" in types
                if is_array:
                    item_types = _primary_types(param_schema.get("items") or {})
                    if item_types and not item_types.issubset(SCALAR_SCHEMA_TYPES):
                        if is_required:
                            raise _UnsupportedOperationError(
                                f"Unsupported non-scalar array item type in required query parameter '{param_name}'."
                            )
                        warnings.append(
                            f"{operation_key}: omitted optional complex array query parameter '{param_name}'."
                        )
                        continue
                elif types and not types.issubset(SCALAR_SCHEMA_TYPES):
                    if is_required:
                        raise _UnsupportedOperationError(
                            f"Unsupported non-scalar required query parameter '{param_name}'."
                        )
                    warnings.append(
                        f"{operation_key}: omitted optional non-scalar query parameter '{param_name}'."
                    )
                    continue

                if param.get("description") and "description" not in param_schema:
                    param_schema["description"] = str(param["description"]).strip()
                query_properties[param_name] = param_schema
                if is_required:
                    query_required.append(param_name)
                query_param_mappings.append(
                    {
                        "explode": explode,
                        "is_array": is_array,
                        "name": param_name,
                        "required": is_required,
                        "style": style,
                    }
                )
            elif param_in in ("cookie", "header"):
                if is_required:
                    raise _UnsupportedOperationError(
                        f"Unsupported required {param_in} parameter '{param_name}'."
                    )
                warnings.append(
                    f"{operation_key}: omitted optional {param_in} parameter '{param_name}'."
                )
            else:
                if is_required:
                    raise _UnsupportedOperationError(
                        f"Unsupported required parameter location '{param_in}' for '{param_name}'."
                    )

        # Request body processing
        body_schema: Optional[dict[str, Any]] = None
        body_media_type: Optional[str] = None
        body_required = False

        raw_request_body = operation_obj.get("requestBody")
        if raw_request_body is not None:
            resolved_body = _resolve_refs(raw_request_body, root_doc)
            if isinstance(resolved_body, dict):
                body_required = bool(resolved_body.get("required", False))
                content = resolved_body.get("content")
                if isinstance(content, dict) and content:
                    json_media_key = _extract_json_media_type(content)
                    if json_media_key is not None:
                        media_obj = content[json_media_key]
                        if isinstance(media_obj, dict):
                            body_schema = _normalize_schema(
                                media_obj.get("schema") or {}
                            )
                            body_media_type = json_media_key.lower()
                    else:
                        media_types = ", ".join(sorted(content.keys()))
                        if body_required:
                            raise _UnsupportedOperationError(
                                f"Unsupported required requestBody media type(s): {media_types}."
                            )
                        warnings.append(
                            f"{operation_key}: omitted optional unsupported requestBody media type(s): {media_types}."
                        )

        group_properties: dict[str, Any] = {}
        group_required: list[str] = []

        if path_properties:
            group_properties["path"] = {
                "additionalProperties": False,
                "properties": path_properties,
                "required": sorted(path_required),
                "type": "object",
            }
            group_required.append("path")

        if query_properties:
            group_properties["query"] = {
                "additionalProperties": False,
                "properties": query_properties,
                "required": sorted(query_required),
                "type": "object",
            }
            if query_required:
                group_required.append("query")

        if body_schema is not None:
            group_properties["body"] = body_schema
            if body_required:
                group_required.append("body")

        argument_schema = {
            "additionalProperties": False,
            "properties": group_properties,
            "required": group_required,
            "type": "object",
        }

        private_http_mapping = {
            "body_media_type": body_media_type,
            "body_required": body_required,
            "method": method.upper(),
            "path_params": path_param_mappings,
            "path_template": path,
            "query_params": query_param_mappings,
        }

        return ToolDescriptor(
            format_version=DESCRIPTOR_FORMAT_VERSION,
            operation_key=operation_key,
            operation_id=operation_id,
            public_name=public_name,
            summary=summary,
            description=description,
            argument_schema=argument_schema,
            private_http_mapping=private_http_mapping,
            support_status=SupportStatus.SUPPORTED,
            support_reason=None,
        )
    except _UnsupportedOperationError as exc:
        return ToolDescriptor(
            format_version=DESCRIPTOR_FORMAT_VERSION,
            operation_key=operation_key,
            operation_id=operation_id,
            public_name=public_name,
            summary=summary,
            description=description,
            argument_schema=empty_schema,
            private_http_mapping=empty_mapping,
            support_status=SupportStatus.UNSUPPORTED,
            support_reason=str(exc),
        )


def parse_openapi_spec(import_input: ImportInput) -> SpecParseResult:
    """Parse and normalize an OpenAPI 3.0 or 3.1 specification deterministically."""
    doc = _load_raw_document(import_input)
    _check_nesting_depth(doc, MAX_NESTING_DEPTH)

    warnings: list[str] = []
    if "swagger" in doc and import_input.convert_swagger2:
        doc = convert_swagger2_to_openapi3(doc)
        warnings.append("Converted Swagger 2.0 specification to OpenAPI 3.0.3.")

    openapi_version = _validate_openapi_version(doc)

    canonical_json = json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    sha256_digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    auth_params = _collect_auth_parameters(doc)
    paths = doc.get("paths")
    if paths is None:
        paths = {}
    if not isinstance(paths, dict):
        raise SpecImportError("OpenAPI 'paths' field must be an object.")

    # Collect (operation_key, method, path, path_item, op_obj) in deterministic sorted order.
    collected_ops: list[tuple[str, str, str, dict[str, Any], dict[str, Any]]] = []
    for path_template in sorted(paths.keys()):
        raw_path_item = paths[path_template]
        if not isinstance(raw_path_item, dict):
            continue
        for method in HTTP_METHODS:
            op_obj = raw_path_item.get(method)
            if isinstance(op_obj, dict):
                op_key = f"{method.upper()} {path_template}"
                collected_ops.append(
                    (op_key, method, path_template, raw_path_item, op_obj)
                )

    collected_ops.sort(key=lambda entry: entry[0])

    operations: list[ToolDescriptor] = []
    used_names: set[str] = set()

    for _op_key, method, path_template, path_item, op_obj in collected_ops:
        descriptor = _build_operation_descriptor(
            method=method,
            path=path_template,
            path_item=path_item,
            operation_obj=op_obj,
            root_doc=doc,
            auth_params=auth_params,
            used_names=used_names,
            warnings=warnings,
        )
        operations.append(descriptor)

    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    servers_raw = doc.get("servers") if isinstance(doc.get("servers"), list) else []
    server_urls = [
        str(srv["url"])
        for srv in servers_raw
        if isinstance(srv, dict) and isinstance(srv.get("url"), str)
    ]

    supported_count = sum(
        1 for op in operations if op.support_status == SupportStatus.SUPPORTED
    )
    summary = {
        "servers": server_urls,
        "supported_operations": supported_count,
        "title": str(info.get("title") or ""),
        "total_operations": len(operations),
        "unsupported_operations": len(operations) - supported_count,
        "version": str(info.get("version") or ""),
    }

    return SpecParseResult(
        openapi_version=openapi_version,
        sha256_digest=sha256_digest,
        normalized_spec=doc,
        operations=operations,
        summary=summary,
        warnings=sorted(warnings),
    )


def _matches_type(value: Any, expected_type: str) -> bool:
    """Check whether a Python value conforms to a single JSON Schema type."""
    if expected_type == "null":
        return value is None
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return True


def _validate_value_against_schema(
    value: Any, schema: dict[str, Any], path: str
) -> list[str]:
    """Validate a value recursively against a normalized JSON Schema."""
    errors: list[str] = []

    raw_type = schema.get("type")
    is_nullable = bool(schema.get("nullable", False))
    allowed_types: list[str] = []
    if isinstance(raw_type, str):
        allowed_types = [raw_type]
    elif isinstance(raw_type, list):
        allowed_types = [t for t in raw_type if isinstance(t, str)]

    if value is None:
        if is_nullable or "null" in allowed_types or not allowed_types:
            if "enum" in schema and None not in schema["enum"]:
                errors.append(
                    f"{path}: value None is not in allowed enum {schema['enum']}."
                )
            return errors
        errors.append(f"{path}: expected type {allowed_types}, got null.")
        return errors

    if allowed_types and not any(_matches_type(value, t) for t in allowed_types):
        errors.append(
            f"{path}: expected type {allowed_types}, got {type(value).__name__}."
        )
        return errors

    if "enum" in schema and value not in schema["enum"]:
        errors.append(
            f"{path}: value {value!r} is not in allowed enum {schema['enum']}."
        )

    if isinstance(value, str):
        min_length = schema.get("minLength")
        max_length = schema.get("maxLength")
        pattern = schema.get("pattern")
        if isinstance(min_length, int) and len(value) < min_length:
            errors.append(
                f"{path}: string length {len(value)} is less than minLength {min_length}."
            )
        if isinstance(max_length, int) and len(value) > max_length:
            errors.append(
                f"{path}: string length {len(value)} exceeds maxLength {max_length}."
            )
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            errors.append(
                f"{path}: string {value!r} does not match pattern {pattern!r}."
            )

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        excl_min = schema.get("exclusiveMinimum")
        excl_max = schema.get("exclusiveMaximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            errors.append(f"{path}: value {value} is less than minimum {minimum}.")
        if isinstance(maximum, (int, float)) and value > maximum:
            errors.append(f"{path}: value {value} exceeds maximum {maximum}.")
        if isinstance(excl_min, (int, float)) and value <= excl_min:
            errors.append(
                f"{path}: value {value} must be greater than exclusiveMinimum {excl_min}."
            )
        if isinstance(excl_max, (int, float)) and value >= excl_max:
            errors.append(
                f"{path}: value {value} must be less than exclusiveMaximum {excl_max}."
            )

    if isinstance(value, list):
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if isinstance(min_items, int) and len(value) < min_items:
            errors.append(
                f"{path}: array length {len(value)} is less than minItems {min_items}."
            )
        if isinstance(max_items, int) and len(value) > max_items:
            errors.append(
                f"{path}: array length {len(value)} exceeds maxItems {max_items}."
            )
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(
                    _validate_value_against_schema(item, item_schema, f"{path}[{idx}]")
                )

    if isinstance(value, dict):
        properties = schema.get("properties")
        required = schema.get("required") or []
        for req_key in required:
            if req_key not in value:
                errors.append(f"{path}: missing required field '{req_key}'.")

        add_props = schema.get("additionalProperties", True)
        if isinstance(properties, dict):
            for key, prop_val in value.items():
                if key in properties:
                    errors.extend(
                        _validate_value_against_schema(
                            prop_val, properties[key], f"{path}.{key}"
                        )
                    )
                elif add_props is False:
                    errors.append(f"{path}: unexpected field '{key}'.")
                elif isinstance(add_props, dict):
                    errors.extend(
                        _validate_value_against_schema(
                            prop_val, add_props, f"{path}.{key}"
                        )
                    )

    if "allOf" in schema and isinstance(schema["allOf"], list):
        for sub_schema in schema["allOf"]:
            errors.extend(_validate_value_against_schema(value, sub_schema, path))

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        if not any(
            len(_validate_value_against_schema(value, sub, path)) == 0
            for sub in schema["anyOf"]
        ):
            errors.append(f"{path}: value does not satisfy anyOf constraints.")

    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        matches = sum(
            1
            for sub in schema["oneOf"]
            if len(_validate_value_against_schema(value, sub, path)) == 0
        )
        if matches != 1:
            errors.append(
                f"{path}: value must satisfy exactly one oneOf schema (matched {matches})."
            )

    return errors


def validate_operation_arguments(
    descriptor: ToolDescriptor, arguments: Any
) -> list[str]:
    """Validate grouped operation arguments against a ToolDescriptor's argument_schema."""
    if descriptor.support_status != SupportStatus.SUPPORTED:
        return [
            f"Operation '{descriptor.operation_key}' is unsupported: {descriptor.support_reason or 'unknown reason'}."
        ]

    if not isinstance(arguments, dict):
        return ["arguments: expected a JSON object mapping input groups."]

    return _validate_value_against_schema(
        arguments, descriptor.argument_schema, "arguments"
    )


def _infer_source_type(file_path: Path) -> str:
    """Infer importer source_type from a filesystem path extension."""
    suffix = file_path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        return "yaml"
    if suffix in (".html", ".htm"):
        return "swagger_html"
    return "json"


def _main(argv: list[str]) -> int:
    """CLI entrypoint: python -m chatbot_core.importer.parser <path>."""
    if len(argv) < 2:
        sys.stderr.write("Usage: python -m chatbot_core.importer.parser <spec_path>\n")
        return 2

    spec_path = Path(argv[1])
    if not spec_path.is_file():
        sys.stderr.write(f"Error: specification file not found: {spec_path}\n")
        return 1

    try:
        raw_bytes = spec_path.read_bytes()
        result = parse_openapi_spec(
            ImportInput(
                content=raw_bytes,
                source_type=_infer_source_type(spec_path),
            )
        )
    except SpecImportError as exc:
        sys.stderr.write(f"Import error: {exc}\n")
        return 1

    sys.stdout.write(result.to_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
