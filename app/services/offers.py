"""Modus „Wo gibt's das?“ – findet Shops für genau dieses Produkt und
sortiert nach Preis (günstigster / teuerster / Median)."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from ..matching import match_score
from ..models import Identity, Product
from ..providers.fetch import fetch_product
from ..providers.search import domain_of, is_excluded, web_search
from .common import as_completed_limited, offer_payload, price_summary

log = logging.getLogger("pricescout.offers")

SURE = 0.6
MAYBE = 0.45


def build_queries(ident: Identity) -> list[str]:
    q: list[str] = []
    if ident.gtin:
        q.append(ident.gtin)
    base = ident.best_query
    if base and base != ident.gtin:
        q.append(f"{base} kaufen")
        q.append(f"{base} preis")
        if ident.mpn and ident.mpn.lower() not in base.lower():
            q.append(f"{ident.brand} {ident.mpn}".strip())
    return list(dict.fromkeys(q))[:4]


async def collect_urls(queries: list[str], limit: int, excluded: set[str], skip: set[str]) -> list[str]:
    results = await asyncio.gather(*(web_search(q, limit) for q in queries), return_exceptions=True)
    urls: list[str] = []
    per_domain: dict[str, int] = {}
    errors = [r for r in results if isinstance(r, Exception)]
    if errors and len(errors) == len(results):
        raise errors[0]
    # Ergebnisse der Abfragen verschränken -> Vielfalt statt nur Treffer der 1. Abfrage
    lists = [r for r in results if isinstance(r, list)]
    for i in range(max((len(x) for x in lists), default=0)):
        for lst in lists:
            if i >= len(lst):
                continue
            url = lst[i]["url"]
            d = domain_of(url)
            if url in skip or is_excluded(url, excluded) or per_domain.get(d, 0) >= 1:
                continue
            per_domain[d] = per_domain.get(d, 0) + 1
            urls.append(url)
    return urls[: limit + 4]


async def find_offers(ident: Identity, limit: int, excluded: set[str],
                      use_firecrawl: bool = True) -> AsyncIterator[dict]:
    offers: list[dict] = []
    pending: list[Product] = []   # GTIN-Suche ohne Namen: erst bewerten, wenn Name bekannt

    def judge(p: Product) -> dict | None:
        score = match_score(ident, p)
        p.match = score
        if p.price is None or score < MAYBE:
            return None
        return offer_payload(p, uncertain=score < SURE)

    # Ursprungsseite selbst ist ebenfalls ein Angebot
    if ident.source_url and ident.price is not None:
        try:
            src = await fetch_product(ident.source_url, use_firecrawl)
            src.match = 1.0
            o = offer_payload(src, uncertain=False, is_source=True)
            offers.append(o)
            yield {"type": "offer", "offer": o}
        except Exception as exc:  # noqa: BLE001
            log.debug("Ursprungsseite nicht erneut ladbar: %s", type(exc).__name__)

    queries = build_queries(ident)
    yield {"type": "progress", "stage": "search", "message": f"Suche in {len(queries)} Abfragen …"}
    urls = await collect_urls(queries, limit, excluded, skip={ident.source_url})
    yield {"type": "progress", "stage": "scrape", "message": f"Prüfe {len(urls)} Shops …", "total": len(urls)}

    done = 0
    async for _url, product, err in as_completed_limited(urls, lambda u: fetch_product(u, use_firecrawl)):
        done += 1
        yield {"type": "tick", "done": done, "total": len(urls)}
        if err is not None or product is None:
            continue
        if ident.gtin and not ident.name:
            if product.gtin and product.gtin.lstrip("0") == ident.gtin.lstrip("0"):
                ident.name, ident.brand = product.name, product.brand or ident.brand
                ident.image = ident.image or product.image
                ident.category = ident.category or product.category
                yield {"type": "identity", "identity": ident.to_dict()}
            else:
                pending.append(product)
                continue
        o = judge(product)
        if o:
            offers.append(o)
            yield {"type": "offer", "offer": o}

    for product in pending:
        o = judge(product)
        if o:
            offers.append(o)
            yield {"type": "offer", "offer": o}

    yield {"type": "summary", "summary": price_summary(offers, ident.price)}
