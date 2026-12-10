from __future__ import annotations

import socket

import pytest

from apps.integrations.services.ssrf_guard import (
    SsrfBlockedError,
    SsrfPolicy,
    canonicalize_origin,
    sanitize_source_locator,
    validate_outbound_url,
)


def _fake_resolver(ip_list: list[str]):
    def _resolve(hostname, port, type=socket.SOCK_STREAM):
        entries = []
        for ip_str in ip_list:
            family = socket.AF_INET6 if ":" in ip_str else socket.AF_INET
            sockaddr = (
                (ip_str, port, 0, 0) if family == socket.AF_INET6 else (ip_str, port)
            )
            entries.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return entries

    return _resolve


def test_ssrf_blocks_loopback_rfc1918_metadata_and_ipv6_ula():
    blocked_targets = [
        "https://127.0.0.1/api",
        "https://[::1]/api",
        "https://10.0.0.5/internal",
        "https://172.16.10.2/internal",
        "https://192.168.1.50/internal",
        "https://169.254.169.254/latest/meta-data/",
        "https://[fc00::1]/ula",
        "https://[fe80::1]/link-local",
    ]
    for target in blocked_targets:
        with pytest.raises(SsrfBlockedError) as exc_info:
            validate_outbound_url(target, SsrfPolicy.OPERATION_EXEC)
        assert exc_info.value.error_code == "SSRF_BLOCKED"

    # Public hostname resolving to mixed public + private IP (DNS rebinding protection)
    with pytest.raises(SsrfBlockedError) as dns_exc:
        validate_outbound_url(
            "https://rebind.example.com/v1/reports",
            SsrfPolicy.OPERATION_EXEC,
            resolver=_fake_resolver(["93.184.216.34", "10.0.0.12"]),
        )
    assert dns_exc.value.error_code == "SSRF_BLOCKED"

    # IPv4-mapped IPv6 loopback and DNS resolution error are also blocked
    with pytest.raises(SsrfBlockedError):
        validate_outbound_url(
            "https://[::ffff:127.0.0.1]/secret",
            SsrfPolicy.OPERATION_EXEC,
        )

    def _failing_resolver(hostname, port, type=socket.SOCK_STREAM):
        raise socket.gaierror("NXDOMAIN")

    with pytest.raises(SsrfBlockedError):
        validate_outbound_url(
            "https://nonexistent.invalid/v1",
            SsrfPolicy.OPERATION_EXEC,
            resolver=_failing_resolver,
        )

    # Public hostname resolving strictly to public IP succeeds
    validated = validate_outbound_url(
        "https://api.example.com/v1/reports",
        SsrfPolicy.OPERATION_EXEC,
        resolver=_fake_resolver(["93.184.216.34"]),
    )
    assert validated == "https://api.example.com/v1/reports"


def test_ssrf_allows_explicitly_allowlisted_internal_origin(settings):
    settings.CHATBOT_ALLOWED_INTERNAL_ORIGINS = ["http://127.0.0.1:9000"]

    validated = validate_outbound_url(
        "http://127.0.0.1:9000/api/v1/campaigns",
        SsrfPolicy.OPERATION_EXEC,
    )
    assert validated == "http://127.0.0.1:9000/api/v1/campaigns"

    # Different port on same loopback host remains blocked
    with pytest.raises(SsrfBlockedError):
        validate_outbound_url(
            "http://127.0.0.1:9001/api/v1/campaigns",
            SsrfPolicy.OPERATION_EXEC,
        )

    # Explicit parameter override allows internal host even if settings is empty
    settings.CHATBOT_ALLOWED_INTERNAL_ORIGINS = []
    validated_override = validate_outbound_url(
        "http://10.10.0.5:8080/health",
        SsrfPolicy.OPERATION_EXEC,
        allowed_internal_origins=["http://10.10.0.5:8080"],
    )
    assert validated_override == "http://10.10.0.5:8080/health"


def test_ssrf_blocks_embedded_credentials_and_disallowed_schemes():
    invalid_urls = [
        "https://user:pass@api.example.com/v1",
        "https://token@api.example.com/v1",
        "file:///etc/passwd",
        "ftp://api.example.com/spec.json",
        "http://api.example.com/v1",  # plain HTTP not allowlisted
        "",
    ]
    for bad_url in invalid_urls:
        with pytest.raises(SsrfBlockedError) as exc_info:
            validate_outbound_url(
                bad_url,
                SsrfPolicy.SPEC_FETCH,
                resolver=_fake_resolver(["93.184.216.34"]),
            )
        assert exc_info.value.error_code == "SSRF_BLOCKED"


def test_ssrf_distinguishes_spec_fetch_and_operation_exec_policies(settings):
    public_resolver = _fake_resolver(["93.184.216.34"])

    # SPEC_FETCH blocks non-standard port 8443 on public hosts; OPERATION_EXEC permits it
    with pytest.raises(SsrfBlockedError) as spec_exc:
        validate_outbound_url(
            "https://api.example.com:8443/openapi.json",
            SsrfPolicy.SPEC_FETCH,
            resolver=public_resolver,
        )
    assert spec_exc.value.policy == SsrfPolicy.SPEC_FETCH

    allowed_exec = validate_outbound_url(
        "https://api.example.com:8443/v1/campaigns",
        SsrfPolicy.OPERATION_EXEC,
        resolver=public_resolver,
    )
    assert allowed_exec == "https://api.example.com:8443/v1/campaigns"

    # Separate internal allowlist for SPEC_FETCH vs OPERATION_EXEC
    settings.CHATBOT_ALLOWED_INTERNAL_ORIGINS = ["http://127.0.0.1:9100"]
    settings.CHATBOT_SPEC_FETCH_ALLOWED_INTERNAL_ORIGINS = []
    assert (
        validate_outbound_url(
            "http://127.0.0.1:9100/v1/campaigns",
            SsrfPolicy.OPERATION_EXEC,
        )
        == "http://127.0.0.1:9100/v1/campaigns"
    )
    with pytest.raises(SsrfBlockedError) as blocked_spec:
        validate_outbound_url(
            "http://127.0.0.1:9100/openapi.json",
            SsrfPolicy.SPEC_FETCH,
        )
    assert blocked_spec.value.policy == SsrfPolicy.SPEC_FETCH


def test_canonicalize_origin_and_sanitize_source_locator():
    assert (
        canonicalize_origin("HTTPS://Api.Example.COM:443/v1/test?token=abc#frag")
        == "https://api.example.com"
    )
    assert canonicalize_origin("http://Localhost:80/foo") == "http://localhost"
    assert canonicalize_origin("https://[::1]:8443/path") == "https://[::1]:8443"
    assert (
        sanitize_source_locator(
            "https://user:secret@docs.example.com:443/openapi.json?api_key=xyz#top"
        )
        == "https://docs.example.com/openapi.json"
    )
    assert sanitize_source_locator(None) == ""
