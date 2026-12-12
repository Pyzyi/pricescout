"""Geteilte, gepoolte HTTP-Clients (HTTP/2, Keep-Alive).

Es gibt bewusst zwei Clients:

* ``get_client()`` – für die eigenen Dienste (Firecrawl, SearXNG, OpenRouter). Diese laufen
  typischerweise im internen Docker-Netz und dürfen private Adressen nutzen.
* ``get_public_client()`` – für alle Adressen, die aus Nutzereingaben oder Suchergebnissen
  stammen (Shops, Bilder, Preisportale). Jede TCP-Verbindung wird beim Aufbau erneut
  aufgelöst, geprüft und auf die geprüfte IP festgelegt. Damit greifen weder DNS-Rebinding
  noch Weiterleitungen auf interne Adressen.
"""
from __future__ import annotations

import httpcore
import httpx

from ..config import settings
from ..security import UnsafeURLError, resolve_public_ip

# Neutraler Browser-UA: es werden KEINE Nutzer-Header (IP, Cookies, Sprache des
# Endgeräts) an Dritte weitergereicht.
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.7",
    # Kein Brotli: Antworten werden selbst und größenbegrenzt entpackt (siehe fetch.py).
    "Accept-Encoding": "gzip, deflate",
    "DNT": "1",
}

_client: httpx.AsyncClient | None = None
_public_client: httpx.AsyncClient | None = None


class PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Netzwerk-Backend, das nur Verbindungen zu öffentlichen IP-Adressen aufbaut."""

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # noqa: ASYNC109
        if not settings.allow_private_urls:
            try:
                host = await resolve_public_ip(host)
            except UnsafeURLError as exc:
                raise httpcore.ConnectError(str(exc)) from exc
        return await self._inner.connect_tcp(host, port, timeout, local_address, socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):  # noqa: ASYNC109
        raise httpcore.ConnectError("Unix-Sockets sind nicht erlaubt.")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _limits() -> httpx.Limits:
    return httpx.Limits(max_connections=64, max_keepalive_connections=32, keepalive_expiry=30)


def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            http2=True,
            timeout=httpx.Timeout(settings.request_timeout, connect=5.0),
            limits=_limits(),
            headers=BROWSER_HEADERS,
            follow_redirects=False,
        )
    return _client


def get_public_client() -> httpx.AsyncClient:
    global _public_client
    if _public_client is None:
        transport = httpx.AsyncHTTPTransport(http2=True, limits=_limits())
        # httpx reicht kein eigenes Netzwerk-Backend durch; der Pool von httpcore unterstützt
        # es aber offiziell. Abgesichert durch tests/test_security.py::test_public_client_pins_ip.
        transport._pool._network_backend = PublicOnlyBackend()
        _public_client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(settings.request_timeout, connect=5.0),
            headers=BROWSER_HEADERS,
            follow_redirects=False,
            trust_env=False,  # ein Proxy würde die IP-Prüfung umgehen
        )
    return _public_client


async def close_client() -> None:
    global _client, _public_client
    for c in (_client, _public_client):
        if c is not None:
            await c.aclose()
    _client = _public_client = None


class ResponseTooLarge(Exception):
    pass


async def read_capped(r: httpx.Response, max_bytes: int) -> bytes:
    """Liest einen (bereits entpackten) Antwortkörper, höchstens `max_bytes`.

    Schützt auch bei den internen Diensten vor unbegrenzt großen Antworten.
    """
    buf = bytearray()
    async for chunk in r.aiter_bytes():
        buf += chunk
        if len(buf) > max_bytes:
            raise ResponseTooLarge(f"Antwort größer als {max_bytes // (1024 * 1024)} MB")
    return bytes(buf)
