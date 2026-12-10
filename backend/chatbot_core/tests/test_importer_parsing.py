"""Unit tests for OpenAPI 3.0 & 3.1 parsing, determinism, limits, and parameter handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from chatbot_core.importer import (
    DESCRIPTOR_FORMAT_VERSION,
    MAX_NESTING_DEPTH,
    MAX_SPEC_BYTES,
    ImportInput,
    SpecDepthLimitError,
    SpecImportError,
    SpecSizeLimitError,
    SupportStatus,
    UnsupportedSpecVersionError,
    parse_openapi_spec,
)

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "portable"


def test_json_yaml_parity_and_deterministic_digest() -> None:
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Parity API", "version": "1.0.0"},
        "paths": {
            "/items": {
                "get": {
                    "operationId": "listItems",
                    "summary": "List items",
                    "parameters": [
                        {
                            "name": "tag",
                            "in": "query",
                            "schema": {"type": "string", "nullable": True},
                        }
                    ],
                },
                "post": {
                    "operationId": "list_items",
                    "summary": "Collision test",
                },
            },
            "/fallback/{item_id}": {
                "delete": {
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "integer", "minimum": 1},
                        }
                    ]
                }
            },
        },
    }

    json_res = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    yaml_res = parse_openapi_spec(
        ImportInput(content=yaml.safe_dump(spec), source_type="yaml")
    )

    assert json_res.sha256_digest == yaml_res.sha256_digest
    assert json_res.to_json() == yaml_res.to_json()

    ops_by_key = {op.operation_key: op for op in json_res.operations}
    assert ops_by_key["GET /items"].public_name == "list_items"
    assert ops_by_key["POST /items"].public_name == "list_items_2"
    assert (
        ops_by_key["DELETE /fallback/{item_id}"].public_name
        == "delete_fallback_item_id"
    )

    tag_schema = ops_by_key["GET /items"].argument_schema["properties"]["query"][
        "properties"
    ]["tag"]
    assert tag_schema["type"] == ["string", "null"]
    assert ops_by_key["GET /items"].format_version == DESCRIPTOR_FORMAT_VERSION


def test_demo_analytics_matches_golden_fixture() -> None:
    spec_path = FIXTURES_DIR / "demo_analytics_openapi_31.json"
    expected_path = FIXTURES_DIR / "expected_demo_analytics_descriptors_v1.json"

    result = parse_openapi_spec(
        ImportInput(content=spec_path.read_bytes(), source_type="json")
    )
    expected_text = expected_path.read_text(encoding="utf-8").strip()

    assert result.to_json().strip() == expected_text
    assert result.summary["total_operations"] == 6
    assert result.summary["supported_operations"] == 5
    assert result.summary["unsupported_operations"] == 1

    ops_by_key = {op.operation_key: op for op in result.operations}
    assert (
        ops_by_key["POST /api/v1/uploads"].support_status == SupportStatus.UNSUPPORTED
    )
    assert "multipart/form-data" in (
        ops_by_key["POST /api/v1/uploads"].support_reason or ""
    )
    list_campaigns_props = ops_by_key["GET /api/v1/campaigns"].argument_schema[
        "properties"
    ]
    assert "header" not in list_campaigns_props


def test_rejects_swagger_20_and_unsupported_versions() -> None:
    swagger_20 = {
        "swagger": "2.0",
        "info": {"title": "Old", "version": "1.0"},
        "paths": {},
    }
    with pytest.raises(UnsupportedSpecVersionError, match="Swagger 2.0"):
        parse_openapi_spec(
            ImportInput(content=json.dumps(swagger_20), source_type="json")
        )

    missing_version = {"info": {"title": "None", "version": "1.0"}, "paths": {}}
    with pytest.raises(UnsupportedSpecVersionError, match="Missing or invalid"):
        parse_openapi_spec(
            ImportInput(content=json.dumps(missing_version), source_type="json")
        )

    future_version = {
        "openapi": "4.0.0",
        "info": {"title": "Future", "version": "1.0"},
        "paths": {},
    }
    with pytest.raises(
        UnsupportedSpecVersionError, match="Unsupported OpenAPI version"
    ):
        parse_openapi_spec(
            ImportInput(content=json.dumps(future_version), source_type="json")
        )

    with pytest.raises(SpecImportError, match="Invalid JSON"):
        parse_openapi_spec(ImportInput(content="{bad json", source_type="json"))

    with pytest.raises(SpecImportError, match="must be a JSON/YAML object"):
        parse_openapi_spec(ImportInput(content="[]", source_type="json"))


def test_enforces_size_and_nesting_depth_caps() -> None:
    oversized = b" " * (MAX_SPEC_BYTES + 1)
    with pytest.raises(SpecSizeLimitError, match="exceeds limit"):
        parse_openapi_spec(ImportInput(content=oversized, source_type="json"))

    deep_node: dict = {"type": "string"}
    for _ in range(MAX_NESTING_DEPTH + 2):
        deep_node = {"nested": deep_node}
    deep_spec = {
        "openapi": "3.1.0",
        "info": {"title": "Deep", "version": "1.0"},
        "paths": {},
        "x-deep": deep_node,
    }
    with pytest.raises(SpecDepthLimitError, match="nesting depth"):
        parse_openapi_spec(
            ImportInput(content=json.dumps(deep_spec), source_type="json")
        )


def test_parameter_precedence_and_auth_stripping() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Params API", "version": "1.0.0"},
        "components": {
            "securitySchemes": {
                "apiKeyHeader": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Custom-Token",
                },
                "apiKeyQuery": {"type": "apiKey", "in": "query", "name": "api_key"},
            }
        },
        "paths": {
            "/widgets/{widget_id}": {
                "parameters": [
                    {
                        "name": "widget_id",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "limit",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "integer", "maximum": 10},
                    },
                    {
                        "name": "Authorization",
                        "in": "header",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "X-Custom-Token",
                        "in": "header",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                    {
                        "name": "api_key",
                        "in": "query",
                        "required": True,
                        "schema": {"type": "string"},
                    },
                ],
                "get": {
                    "operationId": "get_widget",
                    "parameters": [
                        {
                            "name": "limit",
                            "in": "query",
                            "required": True,
                            "schema": {"type": "integer", "minimum": 1, "maximum": 100},
                        },
                        {
                            "name": "ids",
                            "in": "query",
                            "style": "form",
                            "explode": False,
                            "schema": {"type": "array", "items": {"type": "string"}},
                        },
                    ],
                },
            }
        },
    }

    result = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    op = result.operations[0]
    assert op.support_status == SupportStatus.SUPPORTED

    query_schema = op.argument_schema["properties"]["query"]
    assert "api_key" not in query_schema["properties"]
    assert query_schema["required"] == ["limit"]
    assert query_schema["properties"]["limit"]["maximum"] == 100
    assert query_schema["properties"]["ids"]["type"] == "array"

    query_mappings = {m["name"]: m for m in op.private_http_mapping["query_params"]}
    assert query_mappings["ids"]["explode"] is False
    assert query_mappings["ids"]["is_array"] is True
    assert "header" not in op.argument_schema["properties"]
