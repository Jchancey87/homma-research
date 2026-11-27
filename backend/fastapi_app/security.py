"""
fastapi_app/security.py
~~~~~~~~~~~~~~~~~~~~~~~
Defense-in-depth authentication for mutating HTTP routes, WebSockets (/ws/*),
and static chart storage (/storage/*).

Supported authentication mechanisms:
  1. Bearer token:   ``Authorization: Bearer <API_AUTH_TOKEN>``
  2. API key header: ``X-API-Key: <API_AUTH_TOKEN>``
  3. Query token:    ``?token=<API_AUTH_TOKEN>`` (for WebSocket & <img> fallback)
  4. Trusted proxy identity header (e.g. Pangolin ``Remote-User`` / ``X-Pangolin-User``)
     accepted ONLY when the peer IP is in ``TRUSTED_PROXY_IPS`` (default loopback)
     and, if ``TRUSTED_PROXY_SECRET`` is configured, ``X-Proxy-Secret`` matches.
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
from dataclasses import dataclass
from typing import Mapping, Optional
from urllib.parse import urlparse

from fastapi import HTTPException, Request, UploadFile, WebSocket

from .config import settings

log = logging.getLogger(__name__)

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
PROTECTED_GET_PREFIXES = (
    "/storage/",
    "/api/market/tape-coach/",
    "/api/market/debug/",
)
_UPLOAD_CHUNK_BYTES = 64 * 1024
_BLOCKED_HOSTNAMES = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
})


@dataclass(frozen=True)
class AuthIdentity:
    subject: str
    method: str  # "bearer" | "api_key" | "query_token" | "trusted_header" | "disabled"


def _ci_get(headers: Mapping[str, str], name: str) -> str:
    """Case-insensitive lookup across Starlette Headers or plain dicts."""
    val = headers.get(name)
    if val is not None:
        return val
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return ""


def _constant_time_eq(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def extract_auth_identity(
    headers: Mapping[str, str],
    query_params: Mapping[str, str],
    client_host: Optional[str],
) -> tuple[Optional[AuthIdentity], bool]:
    """Evaluate request credentials.

    Returns ``(identity, credentials_were_supplied)`` so callers can distinguish
    ``401 Unauthorized`` (missing credentials) from ``403 Forbidden`` (invalid
    credentials).
    """
    if not settings.auth_enabled:
        return AuthIdentity(subject="auth-disabled", method="disabled"), False

    configured_token = settings.api_auth_token
    supplied = False

    # 1. Authorization: Bearer <token>
    auth_header = _ci_get(headers, "Authorization").strip()
    if auth_header:
        supplied = True
        if auth_header.lower().startswith("bearer "):
            presented = auth_header[7:].strip()
            if configured_token and _constant_time_eq(presented, configured_token):
                return AuthIdentity(subject="api-token", method="bearer"), True

    # 2. X-API-Key: <token>
    api_key = _ci_get(headers, "X-API-Key").strip()
    if api_key:
        supplied = True
        if configured_token and _constant_time_eq(api_key, configured_token):
            return AuthIdentity(subject="api-token", method="api_key"), True

    # 3. Query param ?token=<token> (needed for browser WebSockets & <img> tags)
    query_token = (query_params.get("token") or "").strip()
    if query_token:
        supplied = True
        if configured_token and _constant_time_eq(query_token, configured_token):
            return AuthIdentity(subject="api-token", method="query_token"), True

    # 4. Pangolin / reverse-proxy trusted identity headers
    for header_name in settings.trusted_auth_headers:
        user_val = _ci_get(headers, header_name).strip()
        if not user_val:
            continue
        supplied = True
        if client_host and client_host in settings.trusted_proxy_ips:
            if settings.trusted_proxy_secret:
                proxy_secret = _ci_get(headers, "X-Proxy-Secret").strip()
                if not _constant_time_eq(proxy_secret, settings.trusted_proxy_secret):
                    log.warning(
                        "[auth] Rejected trusted header %s from %s: invalid X-Proxy-Secret",
                        header_name, client_host,
                    )
                    continue
            return AuthIdentity(subject=user_val, method="trusted_header"), True
        else:
            log.warning(
                "[auth] Ignored spoofed trusted header %s from untrusted peer %s",
                header_name, client_host,
            )

    return None, supplied


def requires_http_auth(method: str, path: str) -> bool:
    """Return True if an HTTP request requires authentication."""
    upper_method = method.upper()
    if upper_method == "OPTIONS":
        return False
    if path == "/storage" or any(path.startswith(prefix) for prefix in PROTECTED_GET_PREFIXES):
        return True
    if upper_method in MUTATING_METHODS:
        return True
    return False


async def read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    """Stream-read an UploadFile in chunks and abort with 413 before buffering oversized payloads."""
    if upload.size is not None and upload.size > max_bytes:
        limit_mb = max(1, max_bytes // (1024 * 1024))
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {limit_mb} MB upload limit.",
        )

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            limit_mb = max(1, max_bytes // (1024 * 1024))
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds {limit_mb} MB upload limit.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def validate_external_url(url: str) -> str:
    """Validate that a user-supplied URL is safe for server-side HTTP fetches (SSRF guard).

    Allows only http/https public hosts; rejects localhost, internal hostnames,
    and private/loopback/link-local/reserved IP literals.
    """
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must use http or https scheme")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise ValueError("URL must include a hostname")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(".local") or hostname.endswith(".internal"):
        raise ValueError(f"URL targets a disallowed internal host: {hostname}")
    try:
        ip = ipaddress.ip_address(hostname)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError(f"URL targets a non-public IP address: {hostname}")
    except ValueError as exc:
        if "non-public IP" in str(exc):
            raise
        # Not an IP literal (normal domain name) — allowed
    return cleaned


async def require_auth(request: Request) -> AuthIdentity:
    """FastAPI dependency enforcing authentication on an endpoint."""
    client_host = request.client.host if request.client else None
    identity, supplied = extract_auth_identity(request.headers, request.query_params, client_host)
    if identity is None:
        status_code = 403 if supplied else 401
        detail = "Invalid authentication credentials" if supplied else "Authentication required"
        raise HTTPException(
            status_code=status_code,
            detail=detail,
            headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
        )
    return identity


def authenticate_websocket(websocket: WebSocket) -> Optional[AuthIdentity]:
    """Authenticate a WebSocket handshake prior to ``websocket.accept()``."""
    client_host = websocket.client.host if websocket.client else None
    identity, _ = extract_auth_identity(websocket.headers, websocket.query_params, client_host)
    return identity
