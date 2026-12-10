"""Unit tests for RFC 6901 JSON Pointer resolution and scoped workflow bindings."""

from __future__ import annotations

import pytest

from chatbot_core.workflow.pointer import (
    BindingResolutionError,
    PointerResolutionError,
    decode_pointer_tokens,
    resolve_binding,
    resolve_json_pointer,
    validate_binding_value,
)


def test_rfc6901_pointer_escapes_and_array_indexing() -> None:
    doc = {
        "a/b": {
            "c~d": [
                {"~1": "literal_tilde_one"},
                {"nested": 42},
            ]
        },
        "": "empty_key_val",
    }

    assert resolve_json_pointer(doc, "") == doc
    assert resolve_json_pointer(doc, "/") == "empty_key_val"
    assert decode_pointer_tokens("/a~1b/c~0d/0/~01") == ["a/b", "c~d", "0", "~1"]
    assert resolve_json_pointer(doc, "/a~1b/c~0d/0/~01") == "literal_tilde_one"
    assert resolve_json_pointer(doc, "/a~1b/c~0d/1/nested") == 42


def test_rfc6901_pointer_invalid_syntax_and_missing_paths() -> None:
    doc = {"items": ["zero", "one"], "scalar": 10}

    with pytest.raises(PointerResolutionError, match="must start with '/'"):
        resolve_json_pointer(doc, "items/0")

    with pytest.raises(PointerResolutionError, match="escaped"):
        resolve_json_pointer(doc, "/items/~2")

    with pytest.raises(PointerResolutionError, match="missing object key"):
        resolve_json_pointer(doc, "/does_not_exist")

    with pytest.raises(PointerResolutionError, match="invalid array index"):
        resolve_json_pointer(doc, "/items/01")

    with pytest.raises(PointerResolutionError, match="out of bounds"):
        resolve_json_pointer(doc, "/items/5")

    with pytest.raises(PointerResolutionError, match="cannot traverse"):
        resolve_json_pointer(doc, "/scalar/sub")


def test_scoped_bindings_state_input_response_and_nested_objects() -> None:
    state = {"campaign_id": "cmp_1", "date_range": {"start_date": "2026-11-01"}}
    input_data = {"format": "csv"}
    last_response = {"data": {"report_id": "rep_7", "tags": ["q4"]}}

    binding = {
        "body": {
            "campaign_id": "state.campaign_id",
            "start": "state.date_range.start_date",
            "format": "input.format",
            "report_id": "response:/data/report_id",
            "explicit_ref": {"$ref": "response:/data/tags/0"},
            "literal_str": "https://api.acme-analytics.example/callback",
            "literal_list": [1, True, "state.campaign_id"],
        }
    }

    resolved = resolve_binding(binding, state, input_data, last_response)
    assert resolved == {
        "body": {
            "campaign_id": "cmp_1",
            "start": "2026-11-01",
            "format": "csv",
            "report_id": "rep_7",
            "explicit_ref": "q4",
            "literal_str": "https://api.acme-analytics.example/callback",
            "literal_list": [1, True, "cmp_1"],
        }
    }


def test_forbidden_expressions_and_unknown_prefixes_rejected() -> None:
    forbidden_samples = [
        "env.OPENAI_API_KEY",
        "os.environ",
        "python:1+1",
        "expr:state.a + state.b",
        "${state.campaign_id}",
        "{{state.campaign_id}}",
        "eval('__import__(\"os\")')",
        "exec('x=1')",
        "lambda x: x",
        "state.__class__",
        "state.campaign_id + '_x'",
        "input.",
        {"$ref": "unknown.key"},
        {"$ref": "literal_without_prefix"},
    ]

    for sample in forbidden_samples:
        with pytest.raises(BindingResolutionError):
            validate_binding_value(sample)
        with pytest.raises(BindingResolutionError):
            resolve_binding(sample, state={"campaign_id": "cmp_1"})


def test_binding_resolution_missing_context_errors() -> None:
    with pytest.raises(BindingResolutionError, match="missing key"):
        resolve_binding("state.missing", state={})

    with pytest.raises(BindingResolutionError, match="unavailable"):
        resolve_binding("input.field", state={}, input_data=None)

    with pytest.raises(BindingResolutionError, match="no upstream response"):
        resolve_binding("response:/data/id", state={}, last_response=None)

    with pytest.raises(BindingResolutionError, match="Invalid response pointer"):
        resolve_binding("response:bad_pointer", state={}, last_response={"data": {}})
