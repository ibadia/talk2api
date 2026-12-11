"""Revision diffing for imported OpenAPI tool descriptors."""

from __future__ import annotations

from typing import Any, Sequence

from chatbot_core.importer.types import (
    OperationDiffItem,
    SpecDiff,
    SupportStatus,
    ToolDescriptor,
)


def _schema_types(schema: dict[str, Any]) -> set[str]:
    raw_type = schema.get("type")
    if isinstance(raw_type, str):
        return {raw_type}
    if isinstance(raw_type, list):
        return {t for t in raw_type if isinstance(t, str)}
    return set()


def _detect_breaking_schema_changes(
    prev_schema: dict[str, Any], new_schema: dict[str, Any], path: str = "arguments"
) -> list[str]:
    """Detect breaking input schema changes such as new required inputs or narrowed types."""
    reasons: list[str] = []

    prev_types = _schema_types(prev_schema)
    new_types = _schema_types(new_schema)
    if prev_types and new_types and not prev_types.issubset(new_types):
        reasons.append(
            f"{path}: incompatible type change from {sorted(prev_types)} to {sorted(new_types)}"
        )

    prev_enum = prev_schema.get("enum")
    new_enum = new_schema.get("enum")
    if isinstance(prev_enum, list) and isinstance(new_enum, list):
        removed_values = [val for val in prev_enum if val not in new_enum]
        if removed_values:
            reasons.append(f"{path}: removed allowed enum value(s) {removed_values}")

    prev_required = set(prev_schema.get("required") or [])
    new_required = set(new_schema.get("required") or [])
    added_required = sorted(new_required - prev_required)
    for req_field in added_required:
        reasons.append(f"{path}: added new required input '{req_field}'")

    prev_props = prev_schema.get("properties")
    new_props = new_schema.get("properties")
    if isinstance(prev_props, dict) and isinstance(new_props, dict):
        for prop_name in sorted(set(prev_props.keys()) & set(new_props.keys())):
            reasons.extend(
                _detect_breaking_schema_changes(
                    prev_props[prop_name],
                    new_props[prop_name],
                    f"{path}.{prop_name}",
                )
            )

    prev_items = prev_schema.get("items")
    new_items = new_schema.get("items")
    if isinstance(prev_items, dict) and isinstance(new_items, dict):
        reasons.extend(
            _detect_breaking_schema_changes(prev_items, new_items, f"{path}[]")
        )

    return reasons


def diff_spec_revisions(
    previous_ops: Sequence[ToolDescriptor], new_ops: Sequence[ToolDescriptor]
) -> SpecDiff:
    """Compare two sets of ToolDescriptors and classify added, changed, removed, and breaking items."""
    prev_map = {op.operation_key: op for op in previous_ops}
    new_map = {op.operation_key: op for op in new_ops}

    added: list[OperationDiffItem] = []
    changed: list[OperationDiffItem] = []
    removed: list[OperationDiffItem] = []
    unsupported: list[OperationDiffItem] = []
    breaking_keys: set[str] = set()

    for op_key in sorted(new_map.keys() - prev_map.keys()):
        new_op = new_map[op_key]
        added.append(
            OperationDiffItem(
                operation_key=op_key,
                change_type="added",
                is_breaking=False,
                reasons=["Operation added in new revision"],
                new_public_name=new_op.public_name,
            )
        )

    for op_key in sorted(prev_map.keys() - new_map.keys()):
        prev_op = prev_map[op_key]
        removed.append(
            OperationDiffItem(
                operation_key=op_key,
                change_type="removed",
                is_breaking=True,
                reasons=["Operation removed from specification"],
                previous_public_name=prev_op.public_name,
            )
        )
        breaking_keys.add(op_key)

    for op_key in sorted(prev_map.keys() & new_map.keys()):
        prev_op = prev_map[op_key]
        new_op = new_map[op_key]

        change_reasons: list[str] = []
        is_breaking = False

        if prev_op.support_status != new_op.support_status:
            if new_op.support_status == SupportStatus.UNSUPPORTED:
                is_breaking = True
                change_reasons.append(
                    f"Operation became unsupported: {new_op.support_reason or 'unknown reason'}"
                )
            else:
                change_reasons.append("Operation became supported")

        if prev_op.argument_schema != new_op.argument_schema:
            breaking_schema_reasons = _detect_breaking_schema_changes(
                prev_op.argument_schema, new_op.argument_schema
            )
            if breaking_schema_reasons:
                is_breaking = True
                change_reasons.extend(breaking_schema_reasons)
            else:
                change_reasons.append("Input argument schema updated (non-breaking)")

        if prev_op.private_http_mapping != new_op.private_http_mapping:
            prev_body_req = bool(prev_op.private_http_mapping.get("body_required"))
            new_body_req = bool(new_op.private_http_mapping.get("body_required"))
            if not prev_body_req and new_body_req:
                is_breaking = True
                change_reasons.append("Request body became required")
            else:
                change_reasons.append("HTTP mapping updated")

        if prev_op.public_name != new_op.public_name:
            change_reasons.append(
                f"Public tool name changed from '{prev_op.public_name}' to '{new_op.public_name}'"
            )

        if change_reasons:
            changed.append(
                OperationDiffItem(
                    operation_key=op_key,
                    change_type="changed",
                    is_breaking=is_breaking,
                    reasons=change_reasons,
                    previous_public_name=prev_op.public_name,
                    new_public_name=new_op.public_name,
                )
            )
            if is_breaking:
                breaking_keys.add(op_key)

    for op_key in sorted(new_map.keys()):
        new_op = new_map[op_key]
        if new_op.support_status == SupportStatus.UNSUPPORTED:
            prev_op = prev_map.get(op_key)
            was_supported = (
                prev_op is not None
                and prev_op.support_status == SupportStatus.SUPPORTED
            )
            unsupported.append(
                OperationDiffItem(
                    operation_key=op_key,
                    change_type="unsupported",
                    is_breaking=was_supported,
                    reasons=[new_op.support_reason or "Operation is unsupported"],
                    previous_public_name=prev_op.public_name if prev_op else None,
                    new_public_name=new_op.public_name,
                )
            )

    return SpecDiff(
        added=added,
        changed=changed,
        removed=removed,
        unsupported=unsupported,
        breaking_keys=sorted(breaking_keys),
    )
