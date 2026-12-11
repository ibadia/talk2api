"""Executable security and deployment topology contract tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from apps.users.factories import UserFactory

REPO_ROOT = Path(__file__).resolve().parents[3]

# Audited public endpoints where AllowAny is an intentional product requirement.
# Adding a new public endpoint requires an explicit allowlist entry and review.
AUDITED_ALLOW_ANY_ROUTES = frozenset(
    {
        "healthcheck/",
        "auth/token/",
        "auth/token/refresh/",
        "auth/token/verify/",
        "auth/signup/",
    }
)


def _walk_url_patterns(patterns, prefix: str = "") -> list[tuple[str, URLPattern]]:
    collected: list[tuple[str, URLPattern]] = []
    for entry in patterns:
        route_str = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            collected.extend(_walk_url_patterns(entry.url_patterns, route_str))
        elif isinstance(entry, URLPattern):
            collected.append((route_str, entry))
    return collected


def _view_uses_allow_any(view_cls) -> bool:
    for perm in getattr(view_cls, "permission_classes", ()):
        if perm is AllowAny:
            return True
    return False


def test_drf_defaults_enforce_authentication_throttling_and_pagination():
    drf = settings.REST_FRAMEWORK
    assert drf["DEFAULT_PERMISSION_CLASSES"] == [
        "rest_framework.permissions.IsAuthenticated"
    ]
    assert drf["DEFAULT_PAGINATION_CLASS"] == "utils.pagination.CorePagination"
    assert (
        "rest_framework.throttling.AnonRateThrottle" in drf["DEFAULT_THROTTLE_CLASSES"]
    )
    assert (
        "rest_framework.throttling.UserRateThrottle" in drf["DEFAULT_THROTTLE_CLASSES"]
    )
    assert {"anon", "user", "auth"}.issubset(drf["DEFAULT_THROTTLE_RATES"].keys())


def test_allow_any_endpoints_match_explicit_security_allowlist():
    resolver = get_resolver()
    discovered_public: set[str] = set()

    for route, pattern in _walk_url_patterns(resolver.url_patterns):
        callback = pattern.callback
        view_cls = getattr(callback, "cls", None) or getattr(
            callback, "view_class", None
        )
        if view_cls is None:
            continue
        if _view_uses_allow_any(view_cls):
            discovered_public.add(route)

    unexpected = discovered_public - AUDITED_ALLOW_ANY_ROUTES
    assert not unexpected, (
        "Unexpected AllowAny endpoints detected (secure by default; add to "
        f"AUDITED_ALLOW_ANY_ROUTES only when intentionally public): {sorted(unexpected)}"
    )


@pytest.mark.django_db
def test_swagger_docs_require_admin_user():
    anon_client = APIClient()
    anon_resp = anon_client.get("/docs/?format=openapi")
    assert anon_resp.status_code in {401, 403}

    member = UserFactory.create(
        email="non-staff-docs@example.com",
        is_staff=False,
        is_superuser=False,
    )
    member_client = APIClient()
    member_client.force_authenticate(user=member)
    member_resp = member_client.get("/docs/?format=openapi")
    assert member_resp.status_code == 403


def test_no_coupled_root_compose_file_exists():
    forbidden = (
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    )
    existing = [name for name in forbidden if (REPO_ROOT / name).exists()]
    assert not existing, (
        "Backend and frontend deploy independently; do not add root Compose files: "
        f"{existing}"
    )


def test_security_headers_and_host_defaults_are_hardened():
    assert "*" not in settings.ALLOWED_HOSTS
    assert settings.SECURE_CONTENT_TYPE_NOSNIFF is True
    assert settings.X_FRAME_OPTIONS == "DENY"
    assert r"^healthcheck/$" in settings.SECURE_REDIRECT_EXEMPT
