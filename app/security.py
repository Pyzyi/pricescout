"""Sicherheitsfunktionen: URL-Validierung (SSRF-Schutz), Rate-Limit, Auth, Header."""
from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import socket
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit, urlunsplit

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from .config import settings

TRACKING_PARAMS = {
    "gclid", "fbclid", "msclkid", "dclid", "yclid", "mc_cid", "mc_eid", "_ga", "igshid",
    "srsltid", "ref", "ref_", "tag", "affid", "affiliate", "awc", "partner",
}


class UnsafeURLError(ValueError):
    pass


def clean_url(url: str) -> str:
    """Normalisiert eine URL und entfernt Tracking-Parameter (Datenminimierung)."""
    url = url.strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    parts = urlsplit(url)
    query = "&".join(
        p for p in parts.query.split("&")
        if p and not p.split("=", 1)[0].lower().startswith("utm_")
        and p.split("=", 1)[0].lower() not in TRACKING_PARAMS
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


def _ip_is_private(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return (
        addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
        or addr.is_reserved or addr.is_unspecified
        or (isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None
            and _ip_is_private(str(addr.ipv4_mapped)))
    )


async def assert_public_url(url: str) -> str:
    """Wirft UnsafeURLError, wenn die URL auf interne Netze zeigt (SSRF-Schutz)."""
    url = clean_url(url)
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise UnsafeURLError("Nur http(s)-URLs sind erlaubt.")
    host = parts.hostname
    if not host or len(url) > 2048:
        raise UnsafeURLError("Ungültige URL.")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs mit Zugangsdaten sind nicht erlaubt.")
    if settings.allow_private_urls:
        return url
    if host in {"localhost"} or host.endswith((".local", ".internal", ".lan", ".home.arpa")):
        raise UnsafeURLError("Interne Adressen sind nicht erlaubt.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError("Domain konnte nicht aufgelöst werden.") from exc
    for info in infos:
        if _ip_is_private(info[4][0]):
            raise UnsafeURLError("Interne Adressen sind nicht erlaubt.")
    return url


# --------------------------------------------------------------------- Rate-Limit
class RateLimiter:
    """Gleitendes Fenster im Speicher. Client-Schlüssel werden nur gehasht im RAM
    gehalten und nie persistiert."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[int, deque] = defaultdict(deque)

    def allow(self, client: str) -> bool:
        key = hash(client)
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            return False
        q.append(now)
        if len(self.hits) > 10_000:  # Speicher begrenzen
            self.hits.clear()
        return True


limiter = RateLimiter(settings.rate_limit_per_minute)


def client_id(request: Request) -> str:
    if settings.trust_proxy_headers:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


# -------------------------------------------------------------------- Middleware
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
    "script-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'self'; "
    "base-uri 'none'; form-action 'self'; object-src 'none'"
)


class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path

        # Optionaler Passwortschutz (HTTP Basic). Healthcheck bleibt offen.
        if settings.app_password and path != "/healthz":
            if not _check_basic(request.headers.get("authorization", "")):
                return Response(
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="PriceScout", charset="UTF-8"'},
                )

        if path.startswith("/api/search") or path.startswith("/api/identify"):
            if not limiter.allow(client_id(request)):
                return JSONResponse({"detail": "Zu viele Anfragen – bitte kurz warten."}, status_code=429)

        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), interest-cohort=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response


def _check_basic(header: str) -> bool:
    if not header.lower().startswith("basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
    except Exception:
        return False
    _, _, password = decoded.partition(":")
    return hmac.compare_digest(password.encode(), settings.app_password.encode())
