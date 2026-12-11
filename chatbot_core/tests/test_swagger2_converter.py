"""Unit tests for the pure Swagger 2.0 to OpenAPI 3.0.3 converter."""

from __future__ import annotations

import json

import pytest

from chatbot_core.importer import (
    ImportInput,
    SupportStatus,
    UnsupportedSpecVersionError,
    convert_swagger2_to_openapi3,
    parse_openapi_spec,
)


def test_swagger2_rejected_by_default_and_converted_when_enabled() -> None:
    swagger_doc = {
        "swagger": "2.0",
        "info": {"title": "Legacy API", "version": "1.2.3"},
        "host": "api.legacy.example",
        "basePath": "/v2/",
        "schemes": ["https"],
        "consumes": ["application/json"],
        "produces": ["application/json"],
        "securityDefinitions": {
            "basicAuth": {"type": "basic", "description": "Basic"},
            "apiKeyAuth": {"type": "apiKey", "name": "X-Legacy-Key", "in": "header"},
            "oauthAuth": {
                "type": "oauth2",
                "flow": "accessCode",
                "authorizationUrl": "https://auth.legacy.example/authorize",
                "tokenUrl": "https://auth.legacy.example/token",
                "scopes": {"read": "Read access"},
            },
        },
        "parameters": {
            "PageLimit": {
                "name": "limit",
                "in": "query",
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
            }
        },
        "responses": {
            "ItemResponse": {
                "description": "OK",
                "schema": {"$ref": "#/definitions/Item"},
            }
        },
        "definitions": {
            "Item": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string"},
                    "note": {"type": "string", "x-nullable": True},
                },
            }
        },
        "paths": {
            "/items": {
                "get": {
                    "operationId": "listItems",
                    "parameters": [
                        {"$ref": "#/parameters/PageLimit"},
                        {
                            "name": "tags",
                            "in": "query",
                            "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "csv",
                        },
                        {
                            "name": "X-Legacy-Key",
                            "in": "header",
                            "type": "string",
                            "required": True,
                        },
                    ],
                    "responses": {"200": {"$ref": "#/responses/ItemResponse"}},
                },
                "post": {
                    "operationId": "createItem",
                    "parameters": [
                        {
                            "name": "data",
                            "in": "body",
                            "required": True,
                            "description": "Item payload",
                            "schema": {"$ref": "#/definitions/Item"},
                        }
                    ],
                    "responses": {
                        "201": {
                            "description": "Created",
                            "schema": {"$ref": "#/definitions/Item"},
                        }
                    },
                },
            },
            "/upload": {
                "post": {
                    "operationId": "uploadDoc",
                    "consumes": ["multipart/form-data"],
                    "parameters": [
                        {
                            "name": "file",
                            "in": "formData",
                            "type": "file",
                            "required": True,
                        },
                        {"name": "label", "in": "formData", "type": "string"},
                    ],
                    "responses": {"200": {"description": "Uploaded"}},
                }
            },
        },
    }
    raw = json.dumps(swagger_doc)

    # Strict default still rejects Swagger 2.0
    with pytest.raises(UnsupportedSpecVersionError, match="Swagger 2.0"):
        parse_openapi_spec(ImportInput(content=raw, source_type="json"))

    # Opt-in conversion produces OpenAPI 3.0.3 descriptors
    parsed = parse_openapi_spec(
        ImportInput(content=raw, source_type="json", convert_swagger2=True)
    )
    assert parsed.openapi_version == "3.0.3"
    assert parsed.summary["servers"] == ["https://api.legacy.example/v2"]
    assert "Converted Swagger 2.0 specification to OpenAPI 3.0.3." in parsed.warnings

    sec_schemes = parsed.normalized_spec["components"]["securitySchemes"]
    assert sec_schemes["basicAuth"]["type"] == "http"
    assert sec_schemes["apiKeyAuth"]["type"] == "apiKey"
    assert "authorizationCode" in sec_schemes["oauthAuth"]["flows"]

    ops = {op.operation_key: op for op in parsed.operations}
    assert ops["GET /items"].support_status == SupportStatus.SUPPORTED
    # Auth header declared in securityDefinitions was stripped from model inputs
    assert "header" not in ops["GET /items"].argument_schema["properties"]
    query_mappings = {
        m["name"]: m for m in ops["GET /items"].private_http_mapping["query_params"]
    }
    assert query_mappings["tags"]["explode"] is False

    create_op = ops["POST /items"]
    assert create_op.support_status == SupportStatus.SUPPORTED
    assert create_op.private_http_mapping["body_media_type"] == "application/json"
    assert create_op.private_http_mapping["body_required"] is True
    note_schema = create_op.argument_schema["properties"]["body"]["properties"]["note"]
    assert note_schema["type"] == ["string", "null"]

    upload_op = ops["POST /upload"]
    assert upload_op.support_status == SupportStatus.UNSUPPORTED
    assert "multipart/form-data" in (upload_op.support_reason or "")


def test_convert_swagger2_rejects_non_20_swagger_version() -> None:
    with pytest.raises(UnsupportedSpecVersionError, match="Swagger 1.2"):
        convert_swagger2_to_openapi3(
            {"swagger": "1.2", "info": {"title": "Old", "version": "1"}, "paths": {}}
        )


def test_swagger2_servers_collection_formats_and_response_headers() -> None:
    doc = {
        "swagger": "2.0",
        "info": {"title": "BasePath Only", "version": "1.0"},
        "basePath": "/api",
        "paths": {
            "/search": {
                "get": {
                    "operationId": "search",
                    "parameters": [
                        {
                            "name": "a",
                            "in": "query",
                            "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "multi",
                        },
                        {
                            "name": "b",
                            "in": "query",
                            "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "ssv",
                        },
                        {
                            "name": "c",
                            "in": "query",
                            "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "pipes",
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "OK",
                            "headers": {
                                "X-Total": {
                                    "description": "Total count",
                                    "type": "integer",
                                }
                            },
                        }
                    },
                }
            },
            "/form": {
                "post": {
                    "operationId": "submitForm",
                    "consumes": ["application/x-www-form-urlencoded"],
                    "parameters": [
                        {
                            "name": "field",
                            "in": "formData",
                            "type": "string",
                            "required": True,
                        }
                    ],
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    converted = convert_swagger2_to_openapi3(doc)
    assert converted["servers"] == [{"url": "/api"}]
    get_params = {
        p["name"]: p for p in converted["paths"]["/search"]["get"]["parameters"]
    }
    assert get_params["a"]["explode"] is True
    assert get_params["b"]["style"] == "spaceDelimited"
    assert get_params["c"]["style"] == "pipeDelimited"
    resp_header = converted["paths"]["/search"]["get"]["responses"]["200"]["headers"][
        "X-Total"
    ]
    assert resp_header["schema"]["type"] == "integer"
    assert (
        "application/x-www-form-urlencoded"
        in converted["paths"]["/form"]["post"]["requestBody"]["content"]
    )


def test_complex_synthetic_swagger2_spec_converts_and_parses_cleanly() -> None:
    swagger_doc = {
        "swagger": "2.0",
        "info": {"title": "Acme Legacy Reporting API", "version": "2.0.0"},
        "host": "legacy.acme-analytics.example",
        "basePath": "/api",
        "schemes": ["https"],
        "consumes": ["application/json"],
        "produces": ["application/json"],
        "securityDefinitions": {
            "bearerHeader": {
                "type": "apiKey",
                "name": "Authorization",
                "in": "header",
            }
        },
        "definitions": {
            "DateWindow": {
                "type": "object",
                "required": ["start_date", "end_date"],
                "properties": {
                    "start_date": {"type": "string", "format": "date"},
                    "end_date": {"type": "string", "format": "date"},
                },
            },
            "ReportCreate": {
                "type": "object",
                "required": ["name", "window"],
                "properties": {
                    "name": {"type": "string"},
                    "window": {"$ref": "#/definitions/DateWindow"},
                    "notes": {"type": "string", "x-nullable": True},
                },
            },
            "ReportPatch": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "archived": {"type": "boolean"},
                },
            },
        },
        "paths": {
            "/reports": {
                "get": {
                    "operationId": "listReports",
                    "parameters": [
                        {
                            "name": "status",
                            "in": "query",
                            "type": "string",
                            "enum": ["queued", "completed", "failed"],
                        },
                        {
                            "name": "tags",
                            "in": "query",
                            "type": "array",
                            "items": {"type": "string"},
                            "collectionFormat": "multi",
                        },
                    ],
                    "responses": {"200": {"description": "Report list"}},
                },
                "post": {
                    "operationId": "createReport",
                    "parameters": [
                        {
                            "name": "async",
                            "in": "query",
                            "type": "boolean",
                            "default": True,
                        },
                        {
                            "name": "payload",
                            "in": "body",
                            "required": True,
                            "schema": {"$ref": "#/definitions/ReportCreate"},
                        },
                    ],
                    "responses": {"202": {"description": "Report queued"}},
                },
            },
            "/reports/{report_id}": {
                "parameters": [
                    {
                        "name": "report_id",
                        "in": "path",
                        "type": "string",
                        "required": True,
                    }
                ],
                "get": {
                    "operationId": "getReport",
                    "responses": {"200": {"description": "Report detail"}},
                },
                "patch": {
                    "operationId": "patchReport",
                    "parameters": [
                        {
                            "name": "payload",
                            "in": "body",
                            "required": True,
                            "schema": {"$ref": "#/definitions/ReportPatch"},
                        }
                    ],
                    "responses": {"200": {"description": "Report updated"}},
                },
                "delete": {
                    "operationId": "deleteReport",
                    "responses": {"204": {"description": "Report deleted"}},
                },
            },
            "/reports/{report_id}/attachment": {
                "post": {
                    "operationId": "uploadAttachment",
                    "consumes": ["multipart/form-data"],
                    "parameters": [
                        {
                            "name": "report_id",
                            "in": "path",
                            "type": "string",
                            "required": True,
                        },
                        {
                            "name": "file",
                            "in": "formData",
                            "type": "file",
                            "required": True,
                        },
                    ],
                    "responses": {"201": {"description": "Attachment stored"}},
                }
            },
        },
    }
    raw_bytes = json.dumps(swagger_doc).encode("utf-8")

    with pytest.raises(UnsupportedSpecVersionError, match="Swagger 2.0"):
        parse_openapi_spec(ImportInput(content=raw_bytes, source_type="json"))

    result = parse_openapi_spec(
        ImportInput(content=raw_bytes, source_type="json", convert_swagger2=True)
    )
    assert result.openapi_version == "3.0.3"
    assert result.summary["servers"] == ["https://legacy.acme-analytics.example/api"]
    assert result.summary["total_operations"] == 6
    assert result.summary["supported_operations"] == 5
    assert result.summary["unsupported_operations"] == 1

    ops = {op.operation_key: op for op in result.operations}
    for supported_key in (
        "GET /reports",
        "POST /reports",
        "GET /reports/{report_id}",
        "PATCH /reports/{report_id}",
        "DELETE /reports/{report_id}",
    ):
        assert supported_key in ops
        assert ops[supported_key].support_status == SupportStatus.SUPPORTED

    create_schema = ops["POST /reports"].argument_schema
    assert create_schema["properties"]["body"]["properties"]["window"]["required"] == [
        "end_date",
        "start_date",
    ]
    assert (
        ops["POST /reports/{report_id}/attachment"].support_status
        == SupportStatus.UNSUPPORTED
    )
    assert "multipart/form-data" in (
        ops["POST /reports/{report_id}/attachment"].support_reason or ""
    )
