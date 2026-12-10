"""Executable repository hygiene tests replacing prose rules with CI checks."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from django.core.management import call_command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
MAX_TESTS_PER_FILE = 5
_ENV_CALL_RE = re.compile(
    r"""\benv(?:\.(?:bool|int|float|list|str|db))?\(\s*["']([A-Z][A-Z0-9_]+)["']"""
)


def test_every_test_file_has_at_most_five_tests():
    violations: list[str] = []
    for path in sorted(BACKEND_ROOT.rglob("test_*.py")):
        if ".venv" in path.parts or "venv" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        test_funcs = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        ]
        if len(test_funcs) > MAX_TESTS_PER_FILE:
            violations.append(
                f"{path.relative_to(BACKEND_ROOT)} has {len(test_funcs)} tests (max {MAX_TESTS_PER_FILE})"
            )
    assert not violations, "Split large test files to stay focused:\n" + "\n".join(
        violations
    )


def test_no_pending_uncreated_django_migrations():
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


def test_django_system_check_passes():
    call_command("check", verbosity=0)


def test_env_example_documents_all_core_settings_env_vars():
    settings_src = (BACKEND_ROOT / "core" / "settings.py").read_text(encoding="utf-8")
    env_example = (BACKEND_ROOT / ".env.example").read_text(encoding="utf-8")

    env_vars = set(_ENV_CALL_RE.findall(settings_src))
    if "env.db()" in settings_src:
        env_vars.add("DATABASE_URL")

    missing = sorted(var for var in env_vars if f"{var}=" not in env_example)
    assert not missing, (
        "core/settings.py reads env vars not documented in backend/.env.example: "
        f"{missing}"
    )
