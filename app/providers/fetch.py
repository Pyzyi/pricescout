"""Seitenabruf mit Cache und Strategie „smart“:

1. Cache (SQLite)
2. Direkter Abruf (schnell, ~0,3 s) – reicht für die meisten Shops mit JSON-LD
3. Firecrawl (Headless-Browser) – für JS-Shops, Bot-Schutz oder fehlende Preise
"""
from __future__ import annotations

import asyncio
import codecs
import logging
import re
import zlib
from urllib.parse import urljoin

import httpx

from ..config import settings
from ..db import db
from ..extract.product import extract_product
from ..models import Product
from ..security import UnsafeURLError, assert_public_url
from .firecrawl import FirecrawlError, firecrawl
from .http import get_public_client

log = logging.getLogger("pricescout.fetch")

MAX_HTML_BYTES = 4 * 1024 * 1024
REDIRECT_CODES = (301, 302, 303, 307, 308)
BLOCK_MARKERS = ("captcha", "cf-chl", "access denied", "are you a robot", "bot detection",
                 "enable javascript", "javascript aktivieren", "px-captcha", "datadome")
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([\w-]+)""", re.IGNORECASE)


class FetchError(RuntimeError):
    pass


async def _read_limited(r: httpx.Response, max_bytes: int, truncate: bool) -> bytes:
    """Liest den Body und entpackt gzip/deflate selbst – mit hartem Limit auf die
    *entpackte* Größe (Schutz vor Kompressionsbomben)."""
    encoding = r.headers.get("content-encoding", "").lower().strip()
    if encoding in ("", "identity"):
        decomp = None
    elif encoding in ("gzip", "x-gzip", "deflate"):
        decomp = zlib.decompressobj(zlib.MAX_WBITS | 32)  # gzip und zlib automatisch erkennen
    else:
        raise FetchError("Nicht unterstützte Komprimierung")
    buf = bytearray()
    async for chunk in r.aiter_raw():
        if decomp is not None:
            chunk = decomp.decompress(chunk, max_bytes + 1 - len(buf))
        buf.extend(chunk)
        if len(buf) > max_bytes:
            if truncate:
                return bytes(buf[:max_bytes])
            raise FetchError("Datei zu groß")
    return bytes(buf)


def _decode_html(raw: bytes, header_charset: str | None) -> str:
    charset = header_charset
    if not charset:
        m = _META_CHARSET.search(raw[:4096])
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        codecs.lookup(charset)
    except LookupError:
        charset = "utf-8"
    return raw.decode(charset, errors="replace")


async def _get(url: str, max_redirects: int):
    """Folgt Weiterleitungen manuell; jede Station wird gegen SSRF geprüft.
    Liefert einen offenen Stream-Kontext für die endgültige Antwort."""
    client = get_public_client()
    current = url
    for _ in range(max_redirects + 1):
        current = await assert_public_url(current)
        req = client.build_request("GET", current)
        try:
            r = await client.send(req, stream=True)
        except httpx.HTTPError as exc:
            raise FetchError(type(exc).__name__) from exc
        if r.status_code in REDIRECT_CODES and r.headers.get("location"):
            await r.aclose()
            current = urljoin(current, r.headers["location"])
            continue
        if r.status_code >= 400:
            await r.aclose()
            raise FetchError(f"HTTP {r.status_code}")
        return r
    raise FetchError("Zu viele Weiterleitungen")


async def direct_fetch(url: str, max_redirects: int = 5) -> tuple[str, str]:
    """Holt HTML direkt (max. 4 MB entpackt)."""
    r = await _get(url, max_redirects)
    try:
        ctype = r.headers.get("content-type", "")
        if "html" not in ctype and "xml" not in ctype:
            raise FetchError("Keine HTML-Seite")
        raw = await _read_limited(r, MAX_HTML_BYTES, truncate=True)
        return _decode_html(raw, r.charset_encoding), str(r.url)
    except httpx.HTTPError as exc:
        raise FetchError(type(exc).__name__) from exc
    finally:
        await r.aclose()


async def safe_get_bytes(url: str, max_bytes: int, type_prefix: str = "image/",
                         max_redirects: int = 4) -> tuple[bytes, str]:
    """Lädt eine Ressource mit SSRF-Prüfung bei jedem Redirect und Größenlimit.
    Gibt (Inhalt, Content-Type) zurück."""
    r = await _get(url, max_redirects)
    try:
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if not ctype.startswith(type_prefix):
            raise FetchError("Unerwarteter Inhaltstyp")
        return await _read_limited(r, max_bytes, truncate=False), ctype
    except httpx.HTTPError as exc:
        raise FetchError(type(exc).__name__) from exc
    finally:
        await r.aclose()


async def _firecrawl_scrape(url: str) -> tuple[str, str]:
    html, final = await firecrawl.scrape(url)
    # Firecrawl folgt Weiterleitungen selbst – Ergebnisse von internen Zielen verwerfen.
    try:
        final = await assert_public_url(final or url)
    except UnsafeURLError as exc:
        raise FirecrawlError(str(exc)) from exc
    return html, final


async def parse_product(html: str, url: str) -> Product:
    """Extraktion im Thread-Pool: große Seiten blockieren so nicht den Event-Loop."""
    return await asyncio.to_thread(extract_product, html, url, settings.currency)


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
    except FetchError as exc:
        errors.append(f"direkt: {exc}")
    if use_firecrawl and firecrawl.available:
        try:
            html, final = await _firecrawl_scrape(url)
            if ok(html):
                return html, final
            errors.append("firecrawl: Inhalt blockiert oder unvollständig")
        except FirecrawlError as exc:
            errors.append(f"firecrawl: {exc}")
    raise FetchError("; ".join(errors))


async def fetch_product(url: str, use_firecrawl: bool = True) -> Product:
    """Liefert ein extrahiertes Produkt für eine URL (mit Cache).

    Wird eine URL (oder eine ihrer Weiterleitungen) als intern abgelehnt, wird sie
    bewusst *nicht* an Firecrawl weitergereicht.
    """
    url = await assert_public_url(url)
    fc_ok = use_firecrawl and firecrawl.available
    key = db.cache_key("product", url, "fc" if fc_ok else "direct")
    cached = await db.cache_get(key)
    if cached:
        return Product(**cached)

    product: Product | None = None
    errors: list[str] = []
    try:
        html, final = await direct_fetch(url)
        if not _looks_blocked(html):
            product = await parse_product(html, final)
    except FetchError as exc:
        errors.append(f"direkt: {exc}")

    if fc_ok and (product is None or product.price is None):
        try:
            html, final = await _firecrawl_scrape(url)
            fc_product = await parse_product(html, final)
            if product is None or fc_product.price is not None:
                product = fc_product
        except FirecrawlError as exc:
            errors.append(f"firecrawl: {exc}")

    if product is None:
        raise FetchError("; ".join(errors) or "Seite konnte nicht geladen werden")

    ttl = settings.cache_ttl_seconds if product.price is not None else min(settings.cache_ttl_seconds, 1800)
    await db.cache_set(key, product.__dict__.copy(), ttl)
    return product
