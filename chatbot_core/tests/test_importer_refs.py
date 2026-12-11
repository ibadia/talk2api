"""Unit tests for $ref resolution, unsupported operation flagging, and argument validation."""

from __future__ import annotations

import json

from chatbot_core.importer import (
    ImportInput,
    SupportStatus,
    parse_openapi_spec,
    validate_operation_arguments,
)


def test_local_ref_resolution_and_31_siblings() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Refs API", "version": "1.0.0"},
        "components": {
            "parameters": {
                "OrgId": {
                    "name": "org_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "minLength": 2},
                }
            },
            "schemas": {
                "Item/Payload~1": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {"name": {"type": "string"}},
                }
            },
            "requestBodies": {
                "CreateBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "$ref": "#/components/schemas/Item~1Payload~01",
                                "description": "Sibling override description",
                            }
                        }
                    },
                }
            },
        },
        "paths": {
            "/orgs/{org_id}/items": {
                "post": {
                    "operationId": "create_org_item",
                    "parameters": [{"$ref": "#/components/parameters/OrgId"}],
                    "requestBody": {"$ref": "#/components/requestBodies/CreateBody"},
                }
            }
        },
    }

    result = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    op = result.operations[0]
    assert op.support_status == SupportStatus.SUPPORTED
    assert op.argument_schema["required"] == ["path", "body"]
    assert (
        op.argument_schema["properties"]["body"]["description"]
        == "Sibling override description"
    )
    assert (
        op.argument_schema["properties"]["body"]["properties"]["name"]["type"]
        == "string"
    )


def test_recursive_ref_flagged_per_operation_without_crashing_import() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Recursive API", "version": "1.0.0"},
        "components": {
            "schemas": {
                "TreeNode": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string"},
                        "child": {"$ref": "#/components/schemas/TreeNode"},
                    },
                }
            }
        },
        "paths": {
            "/health": {"get": {"operationId": "health"}},
            "/trees": {
                "post": {
                    "operationId": "create_tree",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/TreeNode"}
                            }
                        },
                    },
                }
            },
        },
    }

    result = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    ops = {op.operation_key: op for op in result.operations}
    assert ops["GET /health"].support_status == SupportStatus.SUPPORTED
    assert ops["POST /trees"].support_status == SupportStatus.UNSUPPORTED
    assert "Recursive $ref cycle" in (ops["POST /trees"].support_reason or "")


def test_external_and_unresolvable_ref_flagged_per_operation() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "External Refs API", "version": "1.0.0"},
        "paths": {
            "/external": {
                "post": {
                    "operationId": "external_op",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "$ref": "https://example.com/schemas/foo.json"
                                }
                            }
                        },
                    },
                }
            },
            "/missing": {
                "post": {
                    "operationId": "missing_op",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/DoesNotExist"}
                            }
                        },
                    },
                }
            },
        },
    }

    result = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    ops = {op.operation_key: op for op in result.operations}
    assert ops["POST /external"].support_status == SupportStatus.UNSUPPORTED
    assert "External or non-local $ref" in (ops["POST /external"].support_reason or "")
    assert ops["POST /missing"].support_status == SupportStatus.UNSUPPORTED
    assert "Unresolvable local $ref" in (ops["POST /missing"].support_reason or "")


def test_unsupported_required_inputs_and_encodings_flagged() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Unsupported Inputs", "version": "1.0.0"},
        "paths": {
            "/binary": {
                "post": {
                    "operationId": "upload_binary",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/octet-stream": {
                                "schema": {"type": "string", "format": "binary"}
                            }
                        },
                    },
                }
            },
            "/deep-query": {
                "get": {
                    "operationId": "deep_query",
                    "parameters": [
                        {
                            "name": "filter",
                            "in": "query",
                            "required": True,
                            "style": "deepObject",
                            "schema": {"type": "object"},
                        }
                    ],
                }
            },
            "/cookie-req": {
                "get": {
                    "operationId": "cookie_req",
                    "parameters": [
                        {
                            "name": "session_id",
                            "in": "cookie",
                            "required": True,
                            "schema": {"type": "string"},
                        }
                    ],
                }
            },
            "/matrix/{id}": {
                "get": {
                    "operationId": "matrix_path",
                    "parameters": [
                        {
                            "name": "id",
                            "in": "path",
                            "required": True,
                            "style": "matrix",
                            "schema": {"type": "string"},
                        }
                    ],
                }
            },
            "/optional-warn": {
                "get": {
                    "operationId": "optional_warn",
                    "parameters": [
                        {
                            "name": "x_trace",
                            "in": "header",
                            "required": False,
                            "schema": {"type": "string"},
                        },
                        {
                            "name": "opt_filter",
                            "in": "query",
                            "required": False,
                            "style": "deepObject",
                            "schema": {"type": "object"},
                        },
                    ],
                }
            },
        },
    }

    result = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    )
    ops = {op.operation_key: op for op in result.operations}
    assert ops["POST /binary"].support_status == SupportStatus.UNSUPPORTED
    assert ops["GET /deep-query"].support_status == SupportStatus.UNSUPPORTED
    assert ops["GET /cookie-req"].support_status == SupportStatus.UNSUPPORTED
    assert ops["GET /matrix/{id}"].support_status == SupportStatus.UNSUPPORTED
    assert ops["GET /optional-warn"].support_status == SupportStatus.SUPPORTED
    assert len(result.warnings) == 2


def test_validate_operation_arguments_constraints() -> None:
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Validate API", "version": "1.0.0"},
        "paths": {
            "/jobs/{job_id}": {
                "post": {
                    "operationId": "run_job",
                    "parameters": [
                        {
                            "name": "job_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string", "pattern": "^job_[0-9]+$"},
                        }
                    ],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["count", "mode", "tags"],
                                    "properties": {
                                        "count": {
                                            "type": "integer",
                                            "minimum": 1,
                                            "maximum": 10,
                                        },
                                        "mode": {
                                            "type": "string",
                                            "enum": ["fast", "full"],
                                        },
                                        "note": {
                                            "type": ["string", "null"],
                                            "minLength": 2,
                                            "maxLength": 20,
                                        },
                                        "tags": {
                                            "type": "array",
                                            "minItems": 1,
                                            "maxItems": 3,
                                            "items": {"type": "string"},
                                        },
                                    },
                                }
                            }
                        },
                    },
                }
            }
        },
    }

    op = parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    ).operations[0]

    valid_args = {
        "path": {"job_id": "job_42"},
        "body": {"count": 5, "mode": "fast", "note": None, "tags": ["a"]},
    }
    assert validate_operation_arguments(op, valid_args) == []

    invalid_args = {
        "path": {"job_id": "bad"},
        "body": {
            "count": True,
            "mode": "unknown",
            "note": "x",
            "tags": [],
            "extra": 123,
        },
        "unknown_group": {},
    }
    errors = validate_operation_arguments(op, invalid_args)
    assert len(errors) >= 6
    assert any("pattern" in err for err in errors)
    assert any("unexpected field 'extra'" in err for err in errors)
    assert any("minItems" in err for err in errors)
