"""Client für eine selbst gehostete SearXNG-Instanz (anonyme Meta-Suche)."""
from __future__ import annotations

import httpx

from ..config import settings
from .http import get_client


class SearchError(RuntimeError):
    pass


async def searxng_search(query: str, limit: int, categories: str = "general") -> list[dict[str, str]]:
    params = {
        "q": query,
        "format": "json",
        "language": f"{settings.language}-{settings.country.upper()}",
        "categories": categories,
        "safesearch": "0",
    }
    try:
        r = await get_client().get(f"{settings.searxng_url}/search", params=params, timeout=12,
                                   headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise SearchError("SearXNG nicht erreichbar") from exc
    if r.status_code == 403:
        raise SearchError("SearXNG: JSON-Format nicht aktiviert (search.formats in settings.yml)")
    if r.status_code >= 400:
        raise SearchError(f"SearXNG Fehler {r.status_code}")
    results = r.json().get("results") or []
    out = []
    for res in results:
        url = res.get("url")
        if url:
            out.append({"url": url, "title": res.get("title", ""), "snippet": res.get("content", ""),
                        "image": res.get("thumbnail") or res.get("img_src") or ""})
        if len(out) >= limit:
            break
    return out


async def searxng_health() -> bool:
    try:
        r = await get_client().get(f"{settings.searxng_url}/healthz", timeout=3)
        return r.status_code < 400
    except httpx.HTTPError:
        return False
