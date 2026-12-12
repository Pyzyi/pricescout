"""Modus „Wo gibt's das?“ – findet Shops für genau dieses Produkt und
sortiert nach Preis (günstigster / teuerster / Median).

Quellen (parallel):
  * Preisportale Geizhals und idealo – komplette Händlerlisten
  * eigene Websuche (SearXNG/Firecrawl) + direkte Auswertung der Shopseiten
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from ..matching import match_score, relaxed_queries, search_text, specs_conflict
from ..models import Identity, Product
from ..providers.fetch import fetch_product
from ..providers.portals import PORTALS, PortalHit, portal_domains, portal_product, portal_search
from ..providers.search import domain_of, is_excluded, web_search
from .common import as_completed_limited, merge_streams, offer_payload, price_summary, shop_key

log = logging.getLogger("pricescout.offers")

SURE = 0.6
MAYBE = 0.45


def build_queries(ident: Identity) -> list[str]:
    q: list[str] = []
    if ident.gtin:
        q.append(ident.gtin)
    base = search_text(ident.best_query)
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


def best_portal_hit(ident: Identity, hits: list[PortalHit]) -> tuple[PortalHit | None, float]:
    """Wählt den passenden Treffer der Portal-Suche."""
    if not hits:
        return None, 0.0
    if ident.gtin and not ident.name:
        return hits[0], 0.9  # EAN-Suche: erster Treffer ist das Produkt
    scored = [(match_score(ident, Product(url=h.url, name=h.name, mpn=h.mpn), strict_gtin=False), h)
              for h in hits]
    scored.sort(key=lambda x: (x[0], x[1].offer_count or 0), reverse=True)
    score, hit = scored[0]
    return (hit, score) if score >= SURE else (None, score)


async def _portal_stream(portal: str, ident: Identity, use_browser: bool) -> AsyncIterator[dict]:
    label = PORTALS[portal]["label"]
    query = ident.gtin if (ident.gtin and not ident.name) else search_text(ident.best_query)
    try:
        hits = await portal_search(portal, query, use_browser)
        if not hits and ident.gtin and query != ident.gtin:
            hits = await portal_search(portal, ident.gtin, use_browser)
        # Portale verlangen alle Suchwörter: ohne Treffer allgemeine Wörter weglassen
        for relaxed in ([] if hits or query == ident.gtin else relaxed_queries(query)):
            hits = await portal_search(portal, relaxed, use_browser)
            if hits:
                break
    except Exception as exc:  # noqa: BLE001 – Portal ist optional
        log.info("%s-Suche fehlgeschlagen: %s", label, type(exc).__name__)
        yield {"type": "progress", "stage": "portal", "message": f"{label} nicht erreichbar"}
        return
    hit, score = best_portal_hit(ident, hits)
    if hit is None:
        yield {"type": "progress", "stage": "portal", "message": f"{label}: kein passendes Produkt gefunden"}
        return
    try:
        pp = await portal_product(portal, hit.url, use_browser)
    except Exception as exc:  # noqa: BLE001 – Portal ist optional
        log.info("%s-Produktseite fehlgeschlagen: %s", label, type(exc).__name__)
        yield {"type": "progress", "stage": "portal", "message": f"{label}: Produktseite nicht lesbar"}
        return
    if pp.name and specs_conflict(ident.best_query, pp.name):
        # Suchtreffer passte, die Produktseite ist aber eine andere Variante (z. B. 2 TB statt 4 TB)
        yield {"type": "progress", "stage": "portal", "message": f"{label}: kein passendes Produkt gefunden"}
        return
    # Identität mit Portaldaten anreichern (Name bei reiner EAN-Suche, Bild, MPN)
    changed = False
    for attr in ("name", "brand", "image", "mpn"):
        if not getattr(ident, attr) and getattr(pp, attr):
            setattr(ident, attr, getattr(pp, attr))
            changed = True
    if changed:
        yield {"type": "identity", "identity": ident.to_dict()}
    yield {"type": "progress", "stage": "portal",
           "message": f"{label}: {len(pp.offers)} Händler für „{pp.name or hit.name}“"}
    for p in pp.offers:
        p.match = round(score, 3)
        yield {"type": "offer", "offer": offer_payload(p, uncertain=False, aggregator=False, via=label,
                                                       portal_url=hit.url)}


async def _web_stream(ident: Identity, limit: int, excluded: set[str], use_browser: bool) -> AsyncIterator[dict]:
    pending: list[Product] = []   # EAN-Suche ohne Namen: erst bewerten, wenn Name bekannt

    def judge(p: Product) -> dict | None:
        score = match_score(ident, p)
        p.match = score
        if p.price is None or score < MAYBE:
            return None
        return offer_payload(p, uncertain=score < SURE)

    queries = build_queries(ident)
    yield {"type": "progress", "stage": "search", "message": f"Websuche mit {len(queries)} Abfragen …"}
    urls = await collect_urls(queries, limit, excluded, skip={ident.source_url})
    yield {"type": "progress", "stage": "scrape", "message": f"Prüfe {len(urls)} Shops …", "total": len(urls)}

    done = 0
    async for _url, product, err in as_completed_limited(urls, lambda u: fetch_product(u, use_browser)):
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
            yield {"type": "offer", "offer": o}

    for product in pending:
        o = judge(product)
        if o:
            yield {"type": "offer", "offer": o}


async def find_offers(ident: Identity, limit: int, excluded: set[str], use_browser: bool = True,
                      portals: list[str] | None = None) -> AsyncIterator[dict]:
    portals = [p for p in (portals or []) if p in PORTALS]
    offers: list[dict] = []
    seen: set[str] = set()

    def add(o: dict) -> bool:
        key = shop_key(o)
        if key and key in seen:
            return False  # gleicher Shop schon aus anderer Quelle vorhanden
        seen.add(key)
        offers.append(o)
        return True

    # Ursprungsseite selbst ist ebenfalls ein Angebot
    if ident.source_url and ident.price is not None:
        try:
            src = await fetch_product(ident.source_url, use_browser)
            src.match = 1.0
            o = offer_payload(src, uncertain=False, is_source=True)
            if add(o):
                yield {"type": "offer", "offer": o}
        except Exception as exc:  # noqa: BLE001
            log.debug("Ursprungsseite nicht erneut ladbar: %s", type(exc).__name__)

    # Portal-Domains nicht zusätzlich als „Shop“ abrufen – sie werden gezielt ausgewertet
    web_excluded = excluded | portal_domains(portals)
    streams = [_portal_stream(p, ident, use_browser) for p in portals]
    streams.append(_web_stream(ident, limit, web_excluded, use_browser))

    async for event in merge_streams(*streams):
        if event["type"] == "offer":
            if add(event["offer"]):
                yield event
        else:
            yield event

    yield {"type": "summary", "summary": price_summary(offers, ident.price)}
