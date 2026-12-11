"""Executable OpenAPI/Swagger documentation contract tests."""

from __future__ import annotations

import re

import pytest
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from apps.users.factories import UserFactory

_CONVERTER_RE = re.compile(r"<(?:[^:>]+:)?([^>]+)>")
_DOMAIN_APP_PREFIXES = ("apps.integrations.", "apps.conversations.")
_HTTP_METHODS = ("get", "post", "put", "patch", "delete")


def _walk_url_patterns(patterns, prefix: str = "") -> list[tuple[str, URLPattern]]:
    collected: list[tuple[str, URLPattern]] = []
    for entry in patterns:
        route_str = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            collected.extend(_walk_url_patterns(entry.url_patterns, route_str))
        elif isinstance(entry, URLPattern):
            collected.append((route_str, entry))
    return collected


def _django_route_to_openapi_path(route: str) -> str:
    return "/" + _CONVERTER_RE.sub(r"{\1}", route.lstrip("/"))


def _get_openapi_schema() -> dict:
    admin = UserFactory.create(
        email="openapi-contract-admin@example.com",
        is_staff=True,
        is_superuser=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    response = client.get("/docs/?format=openapi")
    assert response.status_code == 200
    return response.json()


@pytest.mark.django_db
def test_openapi_schema_generates_and_includes_all_v1_routes():
    schema = _get_openapi_schema()
    documented_paths = set(schema.get("paths", {}).keys())

    expected_paths = set()
    for route, _pattern in _walk_url_patterns(get_resolver().url_patterns):
        if route.startswith("api/v1/") or route.startswith("v1/"):
            expected_paths.add(_django_route_to_openapi_path(route))

    missing = expected_paths - documented_paths
    assert (
        not missing
    ), f"v1 routes missing from generated OpenAPI schema: {sorted(missing)}"


def test_domain_api_views_document_swagger_description_and_responses():
    violations: list[str] = []
    seen_views: set[type] = set()

    for _route, pattern in _walk_url_patterns(get_resolver().url_patterns):
        callback = pattern.callback
        view_cls = getattr(callback, "cls", None) or getattr(
            callback, "view_class", None
        )
        if view_cls is None or view_cls in seen_views:
            continue
        if not view_cls.__module__.startswith(_DOMAIN_APP_PREFIXES):
            continue
        seen_views.add(view_cls)

        for method_name in _HTTP_METHODS:
            handler = view_cls.__dict__.get(method_name)
            if handler is None:
                continue
            meta = getattr(handler, "_swagger_auto_schema", None)
            if not isinstance(meta, dict):
                violations.append(
                    f"{view_cls.__module__}.{view_cls.__name__}.{method_name} missing @swagger_auto_schema"
                )
                continue
            desc = (meta.get("operation_description") or "").strip()
            if not desc:
                violations.append(
                    f"{view_cls.__module__}.{view_cls.__name__}.{method_name} missing operation_description"
                )
            responses = meta.get("responses") or {}
            status_codes = {
                int(code) for code in responses.keys() if str(code).isdigit()
            }
            has_success = any(200 <= code < 300 for code in status_codes)
            has_error = any(code >= 400 for code in status_codes)
            if not (has_success and has_error):
                violations.append(
                    f"{view_cls.__module__}.{view_cls.__name__}.{method_name} must document success and error responses"
                )

    assert not violations, "OpenAPI contract violations:\n" + "\n".join(violations)


@pytest.mark.django_db
def test_openapi_security_headers_documented_on_turn_and_adapter_views():
    schema = _get_openapi_schema()
    required_headers = {
        "X-Upstream-Authorization",
        "X-Provider-Api-Key",
        "X-Provider-Base-Url",
        "X-Provider-Model",
    }
    for path in (
        "/api/v1/conversations/{conversation_id}/turns/",
        "/v1/chat/completions",
    ):
        post_op = schema["paths"][path]["post"]
        header_names = {
            param["name"]
            for param in post_op.get("parameters", [])
            if param.get("in") == "header"
        }
        missing = required_headers - header_names
        assert (
            not missing
        ), f"{path} missing documented request headers in OpenAPI: {sorted(missing)}"
