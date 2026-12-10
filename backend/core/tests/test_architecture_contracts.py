"""Executable architecture contract tests enforcing layer boundaries and API conventions."""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
LEGACY_EXEMPT_APPS = frozenset({"authentications", "users"})
RAW_RESPONSE_ALLOWLIST = frozenset({"OpenAIChatCompletionsAdapterAPIView"})
FORBIDDEN_VIEW_ORM_CALLS = frozenset(
    {"create", "bulk_create", "update", "bulk_update", "delete", "save"}
)


def _iter_domain_view_files() -> list[Path]:
    files: list[Path] = []
    for app_dir in sorted((BACKEND_ROOT / "apps").iterdir()):
        if not app_dir.is_dir() or app_dir.name in LEGACY_EXEMPT_APPS:
            continue
        views_file = app_dir / "api" / "views.py"
        if views_file.exists():
            files.append(views_file)
    return files


def test_chatbot_core_has_zero_django_or_drf_imports():
    violations: list[str] = []
    for py_file in sorted((BACKEND_ROOT / "chatbot_core").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0]
                    if root_mod in {"django", "rest_framework"}:
                        violations.append(
                            f"{py_file.relative_to(BACKEND_ROOT)}:{node.lineno} imports {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".")[0]
                if root_mod in {"django", "rest_framework"}:
                    violations.append(
                        f"{py_file.relative_to(BACKEND_ROOT)}:{node.lineno} imports {node.module}"
                    )
    assert not violations, "chatbot_core must stay framework-free:\n" + "\n".join(
        violations
    )


def test_celery_tasks_contain_no_direct_orm_or_model_imports():
    violations: list[str] = []
    for task_file in sorted((BACKEND_ROOT / "apps").glob("*/tasks.py")):
        tree = ast.parse(task_file.read_text(encoding="utf-8"), filename=str(task_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.endswith(".models")
            ):
                violations.append(
                    f"{task_file.relative_to(BACKEND_ROOT)}:{node.lineno} imports models ({node.module})"
                )
            elif isinstance(node, ast.Attribute) and node.attr == "objects":
                violations.append(
                    f"{task_file.relative_to(BACKEND_ROOT)}:{node.lineno} accesses .objects directly"
                )
    assert not violations, (
        "Celery tasks must delegate business logic and ORM access to services:\n"
        + "\n".join(violations)
    )


def test_domain_api_views_contain_no_direct_orm_mutations():
    violations: list[str] = []
    for view_file in _iter_domain_view_files():
        tree = ast.parse(view_file.read_text(encoding="utf-8"), filename=str(view_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in FORBIDDEN_VIEW_ORM_CALLS:
                    violations.append(
                        f"{view_file.relative_to(BACKEND_ROOT)}:{node.lineno} calls .{node.func.attr}()"
                    )
                if (
                    node.func.attr == "atomic"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "transaction"
                ):
                    violations.append(
                        f"{view_file.relative_to(BACKEND_ROOT)}:{node.lineno} opens transaction.atomic() in view"
                    )
    assert (
        not violations
    ), "API views must keep ORM writes/transactions in services:\n" + "\n".join(
        violations
    )


def test_domain_api_views_use_api_response_envelope():
    violations: list[str] = []
    for view_file in _iter_domain_view_files():
        tree = ast.parse(view_file.read_text(encoding="utf-8"), filename=str(view_file))
        for node in tree.body:
            if (
                not isinstance(node, ast.ClassDef)
                or node.name in RAW_RESPONSE_ALLOWLIST
            ):
                continue
            for sub in ast.walk(node):
                if not (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Name)
                    and sub.func.id == "Response"
                ):
                    continue
                if not sub.args:
                    violations.append(
                        f"{view_file.relative_to(BACKEND_ROOT)}:{sub.lineno} empty Response()"
                    )
                    continue
                first_arg = sub.args[0]
                is_envelope = (
                    isinstance(first_arg, ast.Call)
                    and isinstance(first_arg.func, ast.Attribute)
                    and first_arg.func.attr == "get_response"
                    and isinstance(first_arg.func.value, ast.Name)
                    and first_arg.func.value.id == "APIResponse"
                )
                if not is_envelope:
                    violations.append(
                        f"{view_file.relative_to(BACKEND_ROOT)}:{sub.lineno} in {node.name} returns non-APIResponse payload"
                    )
    assert not violations, (
        "Domain API views must wrap payloads in APIResponse.get_response:\n"
        + "\n".join(violations)
    )


def test_mutating_domain_api_views_validate_with_serializers():
    violations: list[str] = []
    for view_file in _iter_domain_view_files():
        tree = ast.parse(view_file.read_text(encoding="utf-8"), filename=str(view_file))
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if not (
                    isinstance(method, ast.FunctionDef)
                    and method.name in {"post", "put", "patch"}
                ):
                    continue
                has_serializer = any(
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name)
                    and n.func.id.endswith("Serializer")
                    for n in ast.walk(method)
                )
                has_is_valid = any(
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "is_valid"
                    for n in ast.walk(method)
                )
                if not (has_serializer and has_is_valid):
                    violations.append(
                        f"{view_file.relative_to(BACKEND_ROOT)}:{method.lineno} {cls.name}.{method.name} lacks Serializer.is_valid()"
                    )
    assert not violations, (
        "Mutating domain API views must validate inputs with a serializer:\n"
        + "\n".join(violations)
    )
