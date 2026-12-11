"""Unit tests for OpenAPI specification revision diffing."""

from __future__ import annotations

import json

from chatbot_core.importer import (
    ImportInput,
    diff_spec_revisions,
    parse_openapi_spec,
)


def _parse(spec: dict) -> list:
    return parse_openapi_spec(
        ImportInput(content=json.dumps(spec), source_type="json")
    ).operations


def test_diff_classifies_added_removed_and_unchanged() -> None:
    v1 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "1.0"},
        "paths": {
            "/a": {"get": {"operationId": "get_a"}},
            "/b": {"get": {"operationId": "get_b"}},
        },
    }
    v2 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "2.0"},
        "paths": {
            "/a": {"get": {"operationId": "get_a"}},
            "/c": {"post": {"operationId": "create_c"}},
        },
    }

    diff = diff_spec_revisions(_parse(v1), _parse(v2))
    assert [item.operation_key for item in diff.added] == ["POST /c"]
    assert [item.operation_key for item in diff.removed] == ["GET /b"]
    assert diff.changed == []
    assert diff.breaking_keys == ["GET /b"]
    assert diff.to_dict()["breaking_keys"] == ["GET /b"]


def test_diff_detects_breaking_schema_and_body_changes() -> None:
    v1 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "1.0"},
        "paths": {
            "/reports": {
                "post": {
                    "operationId": "create_report",
                    "requestBody": {
                        "required": False,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["name"],
                                    "properties": {
                                        "name": {"type": "string"},
                                        "format": {
                                            "type": "string",
                                            "enum": ["pdf", "csv"],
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
    v2 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "2.0"},
        "paths": {
            "/reports": {
                "post": {
                    "operationId": "create_report",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["name", "campaign_id"],
                                    "properties": {
                                        "name": {"type": "integer"},
                                        "campaign_id": {"type": "string"},
                                        "format": {"type": "string", "enum": ["pdf"]},
                                    },
                                }
                            }
                        },
                    },
                }
            }
        },
    }

    diff = diff_spec_revisions(_parse(v1), _parse(v2))
    assert len(diff.changed) == 1
    item = diff.changed[0]
    assert item.is_breaking is True
    assert diff.breaking_keys == ["POST /reports"]
    joined = " ".join(item.reasons)
    assert "added new required input 'campaign_id'" in joined
    assert "incompatible type change" in joined
    assert "removed allowed enum" in joined


def test_diff_detects_non_breaking_changes() -> None:
    v1 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "1.0"},
        "paths": {
            "/campaigns": {
                "get": {
                    "operationId": "list_campaigns",
                    "parameters": [
                        {"name": "q", "in": "query", "schema": {"type": "string"}}
                    ],
                }
            }
        },
    }
    v2 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "1.1"},
        "paths": {
            "/campaigns": {
                "get": {
                    "operationId": "search_campaigns",
                    "parameters": [
                        {"name": "q", "in": "query", "schema": {"type": "string"}},
                        {"name": "page", "in": "query", "schema": {"type": "integer"}},
                    ],
                }
            }
        },
    }

    diff = diff_spec_revisions(_parse(v1), _parse(v2))
    assert len(diff.changed) == 1
    assert diff.changed[0].is_breaking is False
    assert diff.breaking_keys == []


def test_diff_flags_newly_unsupported_as_breaking_and_lists_unsupported() -> None:
    v1 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "1.0"},
        "paths": {
            "/upload": {
                "post": {
                    "operationId": "upload",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    },
                }
            }
        },
    }
    v2 = {
        "openapi": "3.1.0",
        "info": {"title": "API", "version": "2.0"},
        "paths": {
            "/upload": {
                "post": {
                    "operationId": "upload",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "multipart/form-data": {"schema": {"type": "object"}}
                        },
                    },
                }
            }
        },
    }

    diff = diff_spec_revisions(_parse(v1), _parse(v2))
    assert diff.breaking_keys == ["POST /upload"]
    assert len(diff.unsupported) == 1
    assert diff.unsupported[0].operation_key == "POST /upload"
    assert diff.unsupported[0].is_breaking is True
