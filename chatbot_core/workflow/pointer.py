"""RFC 6901 JSON Pointer resolver and scoped workflow binding evaluator."""

from __future__ import annotations

import re
from typing import Any, Optional

_ARRAY_INDEX_RE = re.compile(r"^(0|[1-9][0-9]*)$")
_SEGMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BAD_TILDE_RE = re.compile(r"~(?![01])")

_FORBIDDEN_SUBSTRING_PATTERNS = (
    re.compile(r"\$\{"),
    re.compile(r"\{\{"),
    re.compile(r"\beval\s*\("),
    re.compile(r"\bexec\s*\("),
    re.compile(r"__import__"),
    re.compile(r"\blambda\b"),
)

_FORBIDDEN_PREFIXES = (
    "env.",
    "os.",
    "sys.",
    "globals.",
    "locals.",
    "builtins.",
    "secret.",
    "secrets.",
    "config.",
    "python:",
    "expr:",
    "eval:",
    "js:",
    "jq:",
    "cel:",
    "sh:",
    "bash:",
    "shell:",
    "cmd:",
)


class PointerResolutionError(Exception):
    """Raised when an RFC 6901 JSON Pointer is invalid or cannot be resolved."""


class BindingResolutionError(Exception):
    """Raised when a workflow binding expression is invalid, forbidden, or unresolvable."""


def validate_json_pointer(pointer: str) -> None:
    """Validate RFC 6901 JSON Pointer syntax."""
    if not isinstance(pointer, str):
        raise PointerResolutionError("JSON Pointer must be a string.")
    if pointer == "":
        return
    if not pointer.startswith("/"):
        raise PointerResolutionError(
            f"Invalid JSON Pointer '{pointer}': non-empty pointers must start with '/'."
        )
    if _BAD_TILDE_RE.search(pointer):
        raise PointerResolutionError(
            f"Invalid JSON Pointer '{pointer}': '~' must be escaped as '~0' or '~1'."
        )


def decode_pointer_tokens(pointer: str) -> list[str]:
    """Decode an RFC 6901 JSON Pointer into unescaped path tokens."""
    validate_json_pointer(pointer)
    if pointer == "":
        return []
    return [
        token.replace("~1", "/").replace("~0", "~") for token in pointer[1:].split("/")
    ]


def resolve_json_pointer(document: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 JSON Pointer against a parsed JSON-like document."""
    tokens = decode_pointer_tokens(pointer)
    current = document
    for token in tokens:
        if isinstance(current, dict):
            if token not in current:
                raise PointerResolutionError(
                    f"JSON Pointer '{pointer}' failed: missing object key '{token}'."
                )
            current = current[token]
        elif isinstance(current, list):
            if not _ARRAY_INDEX_RE.match(token):
                raise PointerResolutionError(
                    f"JSON Pointer '{pointer}' failed: invalid array index '{token}'."
                )
            index = int(token)
            if index >= len(current):
                raise PointerResolutionError(
                    f"JSON Pointer '{pointer}' failed: array index {index} out of bounds."
                )
            current = current[index]
        else:
            raise PointerResolutionError(
                f"JSON Pointer '{pointer}' failed: cannot traverse into {type(current).__name__} at '{token}'."
            )
    return current


def _validate_dotted_path(expression: str, prefix: str) -> list[str]:
    """Validate and split a 'state.<key>' or 'input.<key>' reference."""
    remainder = expression[len(prefix) :]
    if not remainder:
        raise BindingResolutionError(
            f"Invalid binding '{expression}': missing key path after '{prefix}'."
        )
    segments = remainder.split(".")
    for seg in segments:
        if not _SEGMENT_RE.match(seg) or seg.startswith("__"):
            raise BindingResolutionError(
                f"Invalid binding '{expression}': disallowed path segment '{seg}'."
            )
    return segments


def _check_forbidden_string(value: str) -> None:
    """Reject template injections, code expressions, and unapproved reference prefixes."""
    lowered = value.strip().lower()
    for prefix in _FORBIDDEN_PREFIXES:
        if lowered.startswith(prefix):
            raise BindingResolutionError(
                f"Forbidden binding prefix in '{value}': only 'state.', 'input.', and 'response:' are allowed."
            )

    for pattern in _FORBIDDEN_SUBSTRING_PATTERNS:
        if pattern.search(value):
            raise BindingResolutionError(
                f"Forbidden expression syntax in '{value}': arbitrary code or template evaluation is not allowed."
            )


def _classify_string_reference(
    value: str,
    *,
    require_ref: bool = False,
    allowed_prefixes: Optional[tuple[str, ...]] = None,
) -> Optional[tuple[str, Any]]:
    """Validate a string binding and return (kind, parsed_target) if it is a reference, or None if literal."""
    _check_forbidden_string(value)

    if value.startswith("state."):
        segments = _validate_dotted_path(value, "state.")
        kind = "state"
        target: Any = segments
    elif value.startswith("input."):
        segments = _validate_dotted_path(value, "input.")
        kind = "input"
        target = segments
    elif value.startswith("response:"):
        pointer = value[len("response:") :]
        try:
            validate_json_pointer(pointer)
        except PointerResolutionError as exc:
            raise BindingResolutionError(
                f"Invalid response pointer in '{value}': {exc}"
            ) from exc
        kind = "response"
        target = pointer
    else:
        if require_ref:
            raise BindingResolutionError(
                f"Expected a scoped reference starting with 'state.', 'input.', or 'response:', got '{value}'."
            )
        return None

    if allowed_prefixes is not None and kind not in allowed_prefixes:
        raise BindingResolutionError(
            f"Binding '{value}' uses prefix '{kind}', which is not permitted here (allowed: {allowed_prefixes})."
        )

    return kind, target


def validate_binding_value(
    value: Any,
    *,
    require_ref: bool = False,
    allowed_prefixes: Optional[tuple[str, ...]] = None,
) -> None:
    """Recursively validate a binding definition without evaluating it."""
    if isinstance(value, str):
        _classify_string_reference(
            value, require_ref=require_ref, allowed_prefixes=allowed_prefixes
        )
        return

    if isinstance(value, dict):
        if list(value.keys()) == ["$ref"]:
            ref_val = value["$ref"]
            if not isinstance(ref_val, str):
                raise BindingResolutionError("'$ref' binding value must be a string.")
            _classify_string_reference(
                ref_val, require_ref=True, allowed_prefixes=allowed_prefixes
            )
            return
        if require_ref:
            raise BindingResolutionError(
                "Expected a scoped reference string or {'$ref': '...'} object."
            )
        for item_val in value.values():
            validate_binding_value(
                item_val, require_ref=False, allowed_prefixes=allowed_prefixes
            )
        return

    if isinstance(value, list):
        if require_ref:
            raise BindingResolutionError("Expected a scoped reference, got list.")
        for item in value:
            validate_binding_value(
                item, require_ref=False, allowed_prefixes=allowed_prefixes
            )
        return

    if require_ref:
        raise BindingResolutionError(
            f"Expected a scoped reference, got {type(value).__name__}."
        )


def _lookup_dotted(
    root: Optional[dict[str, Any]], segments: list[str], expr: str
) -> Any:
    """Resolve dotted segments against a state or input dictionary."""
    if not isinstance(root, dict):
        raise BindingResolutionError(
            f"Cannot resolve '{expr}': source context is unavailable."
        )
    current: Any = root
    for seg in segments:
        if not isinstance(current, dict) or seg not in current:
            raise BindingResolutionError(
                f"Cannot resolve '{expr}': missing key '{seg}'."
            )
        current = current[seg]
    return current


def resolve_binding(
    value: Any,
    state: dict[str, Any],
    input_data: Optional[dict[str, Any]] = None,
    last_response: Any = None,
) -> Any:
    """Resolve a literal, nested mapping, or scoped reference safely with zero eval/exec."""
    if isinstance(value, str):
        classified = _classify_string_reference(value, require_ref=False)
        if classified is None:
            return value
        kind, target = classified
        if kind == "state":
            return _lookup_dotted(state, target, value)
        if kind == "input":
            return _lookup_dotted(input_data, target, value)
        if kind == "response":
            if last_response is None:
                raise BindingResolutionError(
                    f"Cannot resolve '{value}': no upstream response is available."
                )
            try:
                return resolve_json_pointer(last_response, target)
            except PointerResolutionError as exc:
                raise BindingResolutionError(str(exc)) from exc

    if isinstance(value, dict):
        if list(value.keys()) == ["$ref"]:
            ref_val = value["$ref"]
            if not isinstance(ref_val, str):
                raise BindingResolutionError("'$ref' binding value must be a string.")
            classified = _classify_string_reference(ref_val, require_ref=True)
            assert classified is not None
            kind, target = classified
            if kind == "state":
                return _lookup_dotted(state, target, ref_val)
            if kind == "input":
                return _lookup_dotted(input_data, target, ref_val)
            if last_response is None:
                raise BindingResolutionError(
                    f"Cannot resolve '{ref_val}': no upstream response is available."
                )
            try:
                return resolve_json_pointer(last_response, target)
            except PointerResolutionError as exc:
                raise BindingResolutionError(str(exc)) from exc

        return {
            k: resolve_binding(v, state, input_data, last_response)
            for k, v in value.items()
        }

    if isinstance(value, list):
        return [
            resolve_binding(item, state, input_data, last_response) for item in value
        ]

    return value
