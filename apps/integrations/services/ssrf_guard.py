"""SSRF validation and origin canonicalization for outbound spec fetch and API execution."""

from __future__ import annotations

import ipaddress
import socket
from enum import Enum
from typing import Callable, Iterable, Optional
from urllib.parse import urlsplit

from django.conf import settings


class SsrfPolicy(str, Enum):
    """Outbound SSRF enforcement policy separating spec fetches from operation execution."""

    SPEC_FETCH = "spec_fetch"
    OPERATION_EXEC = "operation_exec"


class SsrfBlockedError(ValueError):
    """Raised when an outbound URL violates SSRF safety rules."""

    error_code = "SSRF_BLOCKED"

    def __init__(
        self,
        message: str,
        *,
        policy: Optional[SsrfPolicy] = None,
        error_code: str = "SSRF_BLOCKED",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.policy = policy
        self.error_code = error_code


_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)


def canonicalize_origin(url: str) -> str:
    """Normalize an HTTP(S) URL to canonical 'scheme://host[:port]' with no userinfo or path."""
    if not isinstance(url, str) or not url.strip():
        raise SsrfBlockedError("URL must be a non-empty string.")

    parsed = urlsplit(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SsrfBlockedError(
            f"Unsupported URL scheme '{scheme or 'missing'}'; only http and https are allowed."
        )

    if parsed.username is not None or parsed.password is not None:
        raise SsrfBlockedError("Embedded credentials in URLs are not permitted.")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SsrfBlockedError("URL must include a valid hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SsrfBlockedError(f"Invalid port in URL: {exc}") from exc

    host_display = f"[{hostname}]" if ":" in hostname else hostname
    if (
        port is None
        or (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        return f"{scheme}://{host_display}"
    return f"{scheme}://{host_display}:{port}"


def sanitize_source_locator(url: Optional[str]) -> str:
    """Strip credentials, query strings, and fragments from a source URL for safe persistence."""
    if not url or not isinstance(url, str) or not url.strip():
        return ""
    parsed = urlsplit(url.strip())
    scheme = (parsed.scheme or "").lower()
    hostname = (parsed.hostname or "").strip().lower()
    if not scheme or not hostname:
        return ""
    try:
        port = parsed.port
    except ValueError:
        port = None
    host_display = f"[{hostname}]" if ":" in hostname else hostname
    if (
        port is None
        or (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        origin = f"{scheme}://{host_display}"
    else:
        origin = f"{scheme}://{host_display}:{port}"
    path = parsed.path or ""
    return f"{origin}{path}"[:1000]


def _normalize_allowed_origins(
    policy: SsrfPolicy,
    allowed_internal_origins: Optional[Iterable[str]],
) -> set[str]:
    if allowed_internal_origins is None:
        if policy == SsrfPolicy.SPEC_FETCH:
            raw_origins = getattr(
                settings,
                "CHATBOT_SPEC_FETCH_ALLOWED_INTERNAL_ORIGINS",
                getattr(settings, "CHATBOT_ALLOWED_INTERNAL_ORIGINS", []),
            )
        else:
            raw_origins = getattr(settings, "CHATBOT_ALLOWED_INTERNAL_ORIGINS", [])
    else:
        raw_origins = allowed_internal_origins

    normalized: set[str] = set()
    for raw_origin in raw_origins or []:
        if not raw_origin:
            continue
        try:
            normalized.add(canonicalize_origin(str(raw_origin)))
        except SsrfBlockedError:
            continue
    return normalized


def _is_disallowed_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    ):
        return True

    return any(ip_obj in net for net in _BLOCKED_NETWORKS)


def _resolve_host_ips(
    hostname: str,
    port: int,
    *,
    policy: SsrfPolicy,
    resolver: Callable[..., list],
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        return [ipaddress.ip_address(hostname)]
    except ValueError:
        pass

    try:
        addr_infos = resolver(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SsrfBlockedError(
            f"Unable to resolve hostname '{hostname}': {exc}",
            policy=policy,
        ) from exc

    resolved: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for entry in addr_infos:
        sockaddr = entry[4]
        raw_ip = sockaddr[0]
        # Strip IPv6 zone identifier if present (e.g., fe80::1%en0)
        if "%" in raw_ip:
            raw_ip = raw_ip.split("%", 1)[0]
        resolved.append(ipaddress.ip_address(raw_ip))

    if not resolved:
        raise SsrfBlockedError(
            f"Hostname '{hostname}' resolved to no IP addresses.",
            policy=policy,
        )
    return resolved


def validate_outbound_url(
    url: str,
    policy: SsrfPolicy,
    *,
    allowed_internal_origins: Optional[Iterable[str]] = None,
    resolver: Optional[Callable[..., list]] = None,
) -> str:
    """Validate an outbound URL against scheme, port, credential, and DNS SSRF checks."""
    if not isinstance(policy, SsrfPolicy):
        raise SsrfBlockedError(f"Invalid SSRF policy: {policy!r}")

    try:
        canonical_origin = canonicalize_origin(url)
    except SsrfBlockedError as exc:
        raise SsrfBlockedError(exc.message, policy=policy) from exc

    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if scheme == "https" else 80)

    allowlist = _normalize_allowed_origins(policy, allowed_internal_origins)
    is_allowlisted = canonical_origin in allowlist

    if scheme == "http" and not is_allowlisted:
        raise SsrfBlockedError(
            "Plain HTTP outbound requests are blocked unless the origin is explicitly allowlisted.",
            policy=policy,
        )

    if policy == SsrfPolicy.SPEC_FETCH and not is_allowlisted and port != 443:
        raise SsrfBlockedError(
            f"SPEC_FETCH policy blocks non-standard port {port} for non-allowlisted origins.",
            policy=policy,
        )

    active_resolver = resolver or socket.getaddrinfo
    resolved_ips = _resolve_host_ips(
        hostname,
        port,
        policy=policy,
        resolver=active_resolver,
    )

    if not is_allowlisted:
        for ip_obj in resolved_ips:
            if _is_disallowed_ip(ip_obj):
                raise SsrfBlockedError(
                    f"Outbound target '{hostname}' resolved to disallowed IP address '{ip_obj}'.",
                    policy=policy,
                )

    return url.strip()
