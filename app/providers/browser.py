"""Client für den schlanken Browser-Dienst (Firecrawl ``playwright-service``).

Der Dienst ist ein einzelner Container mit Headless-Chromium und rendert Seiten, deren
Preise erst per JavaScript entstehen. Er bringt eigenen SSRF-Schutz mit (jede Anfrage des
Browsers läuft über einen lokalen Proxy, der interne Ziele blockiert); PriceScout prüft die
finale URL zusätzlich selbst (siehe ``render.py``). Es wird kein KI-Modell benötigt.

API: ``POST /scrape {url, timeout, wait_after_load, headers}`` ->
``{content, pageStatusCode, contentType, url, pageError?}``.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx
import orjson

from ..config import settings
from .errors import RenderError
from .http import ResponseTooLarge, get_client, read_capped

log = logging.getLogger("pricescout.browser")

# JSON-Antwort inkl. HTML; größere Seiten sind für die Preisextraktion ohnehin unbrauchbar.
MAX_RESPONSE_BYTES = 12 * 1024 * 1024
MAX_HTML_CHARS = 4 * 1024 * 1024
HEALTH_TTL = 30.0


class BrowserError(RenderError):
    pass


class Browser:
    name = "browser"

    def __init__(self) -> None:
        self._down_until = 0.0
        self._sem: asyncio.Semaphore | None = None
        self._health: tuple[float, bool] = (0.0, False)

    @property
    def available(self) -> bool:
        return settings.browser_enabled and time.monotonic() >= self._down_until

    def _trip(self, seconds: float = 60.0) -> None:
        """Circuit-Breaker: nach Verbindungsfehlern kurz pausieren statt jeden Abruf zu verzögern."""
        self._down_until = time.monotonic() + seconds

    def _semaphore(self) -> asyncio.Semaphore:
        # Mehr parallele Seiten als der Dienst öffnet, würden dort nur in der Warteschlange
        # auf ein Timeout laufen.
        if self._sem is None:
            self._sem = asyncio.Semaphore(settings.browser_concurrency)
        return self._sem

    async def scrape(self, url: str) -> tuple[str, str]:
        """Gibt (gerendertes HTML, finale URL) zurück."""
        lang, country = settings.language, settings.country.upper()
        payload = {
            "url": url,
            "timeout": settings.browser_timeout * 1000,
            "wait_after_load": settings.browser_wait_ms,
            "headers": {"Accept-Language": f"{lang}-{country},{lang};q=0.9,en;q=0.7"},
        }
        timeout = settings.browser_timeout + settings.browser_wait_ms / 1000 + 10
        async with self._semaphore():
            try:
                async with get_client().stream("POST", f"{settings.browser_url}/scrape",
                                               json=payload, timeout=timeout) as r:
                    status = r.status_code
                    body = await read_capped(r, MAX_RESPONSE_BYTES)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                self._trip()
                raise BrowserError("Browser-Dienst nicht erreichbar") from exc
            except httpx.TimeoutException as exc:
                raise BrowserError("Browser-Dienst Zeitüberschreitung") from exc
            except httpx.HTTPError as exc:
                raise BrowserError(f"Browser-Dienst: {type(exc).__name__}") from exc
            except ResponseTooLarge as exc:
                raise BrowserError(str(exc)) from exc
        if status >= 400:
            raise BrowserError(f"Browser-Dienst Fehler {status}")
        try:
            data = orjson.loads(body)
        except orjson.JSONDecodeError as exc:
            raise BrowserError("Ungültige Antwort vom Browser-Dienst") from exc
        if not isinstance(data, dict):
            raise BrowserError("Ungültige Antwort vom Browser-Dienst")
        page_status = data.get("pageStatusCode")
        if not isinstance(page_status, int) or isinstance(page_status, bool):
            raise BrowserError("Seite konnte nicht geladen werden")
        if page_status >= 400:
            raise BrowserError(f"Seite antwortete mit {page_status}")
        html = data.get("content")
        if not isinstance(html, str) or not html:
            raise BrowserError("Leere Antwort vom Browser-Dienst")
        final = data.get("url")
        return html[:MAX_HTML_CHARS], final if isinstance(final, str) and final else url

    async def health(self) -> bool:
        """Status für die Oberfläche; 30 s zwischengespeichert, da /health Chromium nutzt."""
        if not settings.browser_enabled:
            return False
        checked_at, cached = self._health
        if time.monotonic() - checked_at < HEALTH_TTL:
            return cached
        try:
            r = await get_client().get(f"{settings.browser_url}/health", timeout=4)
            ok = r.status_code < 500
        except httpx.ReadTimeout:
            ok = True   # verbunden, Dienst nur ausgelastet (z. B. Chromium-Start)
        except httpx.HTTPError:
            ok = False
        if ok:
            self._down_until = 0.0
        self._health = (time.monotonic(), ok)
        return ok


browser = Browser()
