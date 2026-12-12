"""Sicherheitsfunktionen: URL-Validierung (SSRF-Schutz), Rate-Limit, Auth, Header."""
from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import re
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


_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.IGNORECASE)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def clean_url(url: str) -> str:
    """Normalisiert eine URL und entfernt Tracking-Parameter (Datenminimierung)."""
    url = url.strip()
    if not _SCHEME_RE.match(url):
        url = "https://" + url
    parts = urlsplit(url)
    query = "&".join(
        p for p in parts.query.split("&")
        if p and not p.split("=", 1)[0].lower().startswith("utm_")
        and p.split("=", 1)[0].lower() not in TRACKING_PARAMS
    )
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


def _ip_is_private(ip: str) -> bool:
    """True für alles, was nicht global routbar ist (privat, Loopback, Link-Local,
    CGNAT/Tailscale, Multicast, reserviert) – auch in IPv6 eingebettete IPv4-Adressen."""
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address):
        embedded = addr.ipv4_mapped or addr.sixtofour
        if embedded is None and addr in _NAT64:
            embedded = ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if embedded is not None:
            return _ip_is_private(str(embedded))
    return not addr.is_global or addr.is_multicast


async def resolve_public_ip(host: str) -> str:
    """Löst einen Host auf und gibt eine öffentliche IP zurück. Wirft UnsafeURLError,
    sobald auch nur eine aufgelöste Adresse intern ist."""
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        raise UnsafeURLError("Interne Adressen sind nicht erlaubt.")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise UnsafeURLError("Domain konnte nicht aufgelöst werden.") from exc
    ips = [info[4][0] for info in infos]
    if not ips or any(_ip_is_private(ip) for ip in ips):
        raise UnsafeURLError("Interne Adressen sind nicht erlaubt.")
    return ips[0]


async def assert_public_url(url: str) -> str:
    """Wirft UnsafeURLError, wenn die URL auf interne Netze zeigt (SSRF-Schutz).
    Die eigentliche Verbindung wird zusätzlich in providers/http.py geprüft."""
    url = clean_url(url)
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise UnsafeURLError("Nur http(s)-URLs sind erlaubt.")
    host = parts.hostname
    if not host or len(url) > 2048:
        raise UnsafeURLError("Ungültige URL.")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs mit Zugangsdaten sind nicht erlaubt.")
    if not settings.allow_private_urls:
        await resolve_public_ip(host)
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
        if len(self.hits) > 10_000:  # Speicher begrenzen: nur abgelaufene Einträge entfernen
            for k in [k for k, v in self.hits.items() if not v or now - v[-1] > 60]:
                del self.hits[k]
        return True


limiter = RateLimiter(settings.rate_limit_per_minute)
# Bilder: eine Ergebnisseite lädt bis zu ~40 Vorschaubilder über den Proxy
image_limiter = RateLimiter(max(settings.rate_limit_per_minute * 10, 120))


def client_id(request: Request) -> str:
    # Hinter einem Reverse-Proxy setzt uvicorn (--proxy-headers, FORWARDED_ALLOW_IPS)
    # request.client bereits auf die echte Client-IP; X-Forwarded-For selbst ist fälschbar.
    return request.client.host if request.client else "unknown"


def _cross_site(request: Request) -> bool:
    """Erkennt Cross-Site-Anfragen aus Browsern (CSRF-Schutz ohne Token)."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    if origin and origin != "null":
        return urlsplit(origin).netloc.lower() != (request.headers.get("host") or "").lower()
    return origin == "null"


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

        if path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"} and _cross_site(request):
            return JSONResponse({"detail": "Anfrage von fremder Seite abgelehnt."}, status_code=403)

        rl = limiter if path == "/api/search" else image_limiter if path == "/api/img" else None
        if rl is not None and not rl.allow(client_id(request)):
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


class BodySizeLimitMiddleware:
    """Begrenzt Request-Bodys *bevor* sie geparst bzw. auf die Platte gespoolt werden."""

    def __init__(self, app, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        length = headers.get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.max_bytes):
            return await _too_large(scope, receive, send)
        seen = 0

        async def limited_receive():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:  # z. B. chunked ohne Content-Length
                    return {"type": "http.disconnect"}
            return message

        await self.app(scope, limited_receive, send)


async def _too_large(scope, receive, send):
    await JSONResponse({"detail": "Anfrage zu groß."}, status_code=413)(scope, receive, send)
