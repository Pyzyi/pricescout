"""Seitenabruf mit Cache und Strategie „smart“:

1. Cache (SQLite)
2. Direkter Abruf (schnell, ~0,3 s) – reicht für die meisten Shops mit JSON-LD
3. Firecrawl (Headless-Browser) – für JS-Shops, Bot-Schutz oder fehlende Preise
"""
from __future__ import annotations

import logging
from urllib.parse import urljoin

import httpx

from ..config import settings
from ..db import db
from ..extract.product import extract_product
from ..models import Product
from ..security import UnsafeURLError, assert_public_url
from .firecrawl import FirecrawlError, firecrawl
from .http import get_client

log = logging.getLogger("pricescout.fetch")

MAX_HTML_BYTES = 4 * 1024 * 1024
BLOCK_MARKERS = ("captcha", "cf-chl", "access denied", "are you a robot", "bot detection",
                 "enable javascript", "javascript aktivieren", "px-captcha", "datadome")


class FetchError(RuntimeError):
    pass


async def direct_fetch(url: str, max_redirects: int = 5) -> tuple[str, str]:
    """Holt HTML direkt. Jeder Redirect wird erneut gegen SSRF geprüft."""
    client = get_client()
    current = url
    for _ in range(max_redirects + 1):
        current = await assert_public_url(current)
        try:
            async with client.stream("GET", current) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    current = urljoin(current, r.headers["location"])
                    continue
                if r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code}")
                ctype = r.headers.get("content-type", "")
                if "html" not in ctype and "xml" not in ctype:
                    raise FetchError("Keine HTML-Seite")
                chunks, size = [], 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_HTML_BYTES:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                return raw.decode(r.encoding or "utf-8", errors="replace"), str(r.url)
        except httpx.HTTPError as exc:
            raise FetchError(type(exc).__name__) from exc
    raise FetchError("Zu viele Weiterleitungen")


async def safe_get_bytes(url: str, max_bytes: int, type_prefix: str = "image/",
                         max_redirects: int = 4) -> tuple[bytes, str]:
    """Lädt eine Ressource mit SSRF-Prüfung bei JEDEM Redirect und Größenlimit.
    Gibt (Inhalt, Content-Type) zurück."""
    client = get_client()
    current = url
    for _ in range(max_redirects + 1):
        current = await assert_public_url(current)
        try:
            async with client.stream("GET", current) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    current = urljoin(current, r.headers["location"])
                    continue
                if r.status_code >= 400:
                    raise FetchError(f"HTTP {r.status_code}")
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if not ctype.startswith(type_prefix):
                    raise FetchError("Unerwarteter Inhaltstyp")
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise FetchError("Datei zu groß")
                return bytes(buf), ctype
        except httpx.HTTPError as exc:
            raise FetchError(type(exc).__name__) from exc
    raise FetchError("Zu viele Weiterleitungen")


def _looks_blocked(html: str) -> bool:
    if len(html) < 1500:
        return True
    head = html[:20000].lower()
    return any(m in head for m in BLOCK_MARKERS)


async def fetch_html(url: str, use_firecrawl: bool = True, require=None) -> tuple[str, str]:
    """Holt rohes HTML: erst direkt, bei Sperre/fehlendem Inhalt über Firecrawl.
    `require(html) -> bool` prüft, ob die erwarteten Inhalte enthalten sind."""
    url = await assert_public_url(url)
    errors: list[str] = []

    def ok(html: str) -> bool:
        return require(html) if require is not None else not _looks_blocked(html)

    try:
        html, final = await direct_fetch(url)
        if ok(html):
            return html, final
        errors.append("direkt: Inhalt blockiert oder unvollständig")
    except (FetchError, UnsafeURLError) as exc:
        errors.append(f"direkt: {exc}")
    if use_firecrawl and firecrawl.available:
        try:
            html, final = await firecrawl.scrape(url)
            if ok(html):
                return html, final
            errors.append("firecrawl: Inhalt blockiert oder unvollständig")
        except FirecrawlError as exc:
            errors.append(f"firecrawl: {exc}")
    raise FetchError("; ".join(errors))


async def fetch_product(url: str, use_firecrawl: bool = True, strategy: str = "smart") -> Product:
    """Liefert ein extrahiertes Produkt für eine URL (mit Cache)."""
    url = await assert_public_url(url)
    key = db.cache_key("product", url)
    cached = await db.cache_get(key)
    if cached:
        return Product(**cached)

    product: Product | None = None
    errors: list[str] = []
    fc_ok = use_firecrawl and firecrawl.available

    if strategy != "firecrawl" or not fc_ok:
        try:
            html, final = await direct_fetch(url)
            if not _looks_blocked(html):
                product = extract_product(html, final, settings.currency)
        except (FetchError, UnsafeURLError) as exc:
            errors.append(f"direkt: {exc}")

    if fc_ok and (product is None or product.price is None):
        try:
            html, final = await firecrawl.scrape(url)
            fc_product = extract_product(html, final, settings.currency)
            if product is None or fc_product.price is not None:
                product = fc_product
        except FirecrawlError as exc:
            errors.append(f"firecrawl: {exc}")

    if product is None:
        raise FetchError("; ".join(errors) or "Seite konnte nicht geladen werden")

    data = product.__dict__.copy()
    ttl = settings.cache_ttl_seconds if product.price is not None else min(settings.cache_ttl_seconds, 1800)
    await db.cache_set(key, data, ttl)
    return product
