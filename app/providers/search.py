"""Einheitliche Websuche mit Fallback: SearXNG <-> Firecrawl /search."""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from ..config import settings
from ..db import db
from .firecrawl import FirecrawlError, firecrawl
from .searxng import SearchError, searxng_search

log = logging.getLogger("pricescout.search")

# Domains, die keine Shops sind (Datenqualität + Performance)
NON_SHOP_DOMAINS = {
    "youtube.com", "youtu.be", "wikipedia.org", "reddit.com", "facebook.com", "instagram.com",
    "tiktok.com", "twitter.com", "x.com", "pinterest.com", "pinterest.de", "linkedin.com",
    "quora.com", "gutefrage.net", "computerbase.de", "chip.de", "heise.de", "golem.de",
    "techradar.com", "theverge.com", "trustedreviews.com", "rtings.com", "stiftung-warentest.de",
    "test.de", "github.com", "medium.com", "spiegel.de", "focus.de", "t3n.de", "netzwelt.de",
    "notebookcheck.com", "notebookcheck.net", "google.com", "bing.com", "duckduckgo.com",
    "manualslib.com", "manua.ls", "bedienungsanleitu.ng", "support.apple.com",
}


def domain_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.").removeprefix("m.")


def is_excluded(url: str, extra: set[str]) -> bool:
    d = domain_of(url)
    blocked = NON_SHOP_DOMAINS | extra
    return any(d == b or d.endswith("." + b) for b in blocked)


async def web_search(query: str, limit: int, provider: str | None = None) -> list[dict[str, str]]:
    provider = (provider or settings.search_provider or "searxng").lower()
    key = db.cache_key("search", provider, query, str(limit))
    cached = await db.cache_get(key)
    if cached is not None:
        return cached

    order = ["firecrawl", "searxng"] if provider == "firecrawl" else ["searxng", "firecrawl"]
    results: list[dict[str, str]] = []
    errors: list[str] = []
    for p in order:
        try:
            if p == "searxng":
                results = await searxng_search(query, limit)
            elif firecrawl.available:
                results = await firecrawl.search(query, limit)
            else:
                continue
            if results:
                break
        except (SearchError, FirecrawlError) as exc:
            errors.append(f"{p}: {exc}")
            log.warning("Suche über %s fehlgeschlagen: %s", p, type(exc).__name__)
    if not results and errors:
        raise SearchError("; ".join(errors))
    await db.cache_set(key, results, min(settings.cache_ttl_seconds, 3 * 3600))
    return results
