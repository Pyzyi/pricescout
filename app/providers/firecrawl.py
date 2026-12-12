"""Client für eine selbst gehostete Firecrawl-Instanz (API v2, Fallback v1).

Es werden ausschließlich die KI-freien Endpunkte genutzt:
`/v2/scrape` mit Format `rawHtml` und `/v2/search`. Die Auswertung der
Seiten passiert regelbasiert in PriceScout – Firecrawl benötigt also KEIN LLM.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from ..config import settings
from .http import get_client

log = logging.getLogger("pricescout.firecrawl")


class FirecrawlError(RuntimeError):
    pass


class Firecrawl:
    def __init__(self) -> None:
        self._down_until = 0.0
        self._api = "v2"

    @property
    def available(self) -> bool:
        return settings.firecrawl_enabled and time.monotonic() >= self._down_until

    def _trip(self, seconds: float = 60.0) -> None:
        """Circuit-Breaker: nach Verbindungsfehlern kurz pausieren statt jeden Request zu verzögern."""
        self._down_until = time.monotonic() + seconds

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings.firecrawl_api_key}", "Content-Type": "application/json"}

    async def _post(self, path: str, payload: dict, timeout: float) -> dict[str, Any]:  # noqa: ASYNC109
        url = f"{settings.firecrawl_url}/{self._api}/{path}"
        try:
            r = await get_client().post(url, json=payload, headers=self._headers, timeout=timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            self._trip()
            raise FirecrawlError("Firecrawl nicht erreichbar") from exc
        except httpx.TimeoutException as exc:
            raise FirecrawlError("Firecrawl Zeitüberschreitung") from exc
        if r.status_code == 404 and self._api == "v2" and "json" not in r.headers.get("content-type", ""):
            self._api = "v1"  # ältere Self-Hosted-Versionen kennen die v2-Route nicht
            return await self._post(path, payload, timeout)
        if r.status_code >= 500:
            raise FirecrawlError(f"Firecrawl Fehler {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            raise FirecrawlError("Ungültige Antwort von Firecrawl") from exc
        if not isinstance(data, dict):
            raise FirecrawlError("Ungültige Antwort von Firecrawl")
        if not data.get("success", r.is_success):
            raise FirecrawlError(str(data.get("error") or f"HTTP {r.status_code}")[:200])
        return data

    async def scrape(self, url: str) -> tuple[str, str]:
        """Gibt (rawHtml, finale URL) zurück."""
        payload = {
            "url": url,
            "formats": ["rawHtml"],
            "onlyMainContent": False,
            "blockAds": True,
            "removeBase64Images": True,
            "timeout": settings.firecrawl_timeout * 1000,
            "location": {
                "country": settings.country.upper(),
                "languages": [f"{settings.language}-{settings.country.upper()}"],
            },
        }
        data = await self._post("scrape", payload, timeout=settings.firecrawl_timeout + 5)
        doc = data.get("data") or {}
        html = doc.get("rawHtml") or doc.get("html") or ""
        meta = doc.get("metadata") or {}
        status = meta.get("statusCode")
        if status and int(status) >= 400:
            raise FirecrawlError(f"Seite antwortete mit {status}")
        return html, meta.get("sourceURL") or meta.get("url") or url

    async def search(self, query: str, limit: int) -> list[dict[str, str]]:
        payload = {"query": query, "limit": limit, "lang": settings.language,
                   "country": settings.country, "timeout": 15000}
        data = await self._post("search", payload, timeout=25)
        raw = data.get("data") or []
        if isinstance(raw, dict):  # v2: {"web": [...], "images": [...]}
            raw = raw.get("web") or []
        return [
            {"url": r.get("url", ""), "title": r.get("title", ""), "snippet": r.get("description", "")}
            for r in raw if isinstance(r, dict) and r.get("url")
        ]

    async def health(self) -> bool:
        if not settings.firecrawl_enabled:
            return False
        try:
            r = await get_client().get(f"{settings.firecrawl_url}/", timeout=3)
            ok = r.status_code < 500
        except httpx.HTTPError:
            ok = False
        if ok:
            self._down_until = 0.0
        return ok


firecrawl = Firecrawl()
