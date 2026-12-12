"""Modus „Alternativen“ – findet vergleichbare Produkte anderer Hersteller.

Regelbasiert: Kategorie aus Breadcrumbs/JSON-LD bzw. Titel ohne Marke/Modell,
Auswertung von Produktseiten und Kategorie-Listen (schema.org ItemList).
Optional (Opt-in) ergänzt ein LLM über OpenRouter konkrete Vorschläge.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator

from ..llm import LLMUnavailable, suggest_alternatives
from ..matching import category_keywords, match_score, normalize, similarity, tokens
from ..models import Identity, Product
from ..providers.fetch import fetch_product
from ..providers.portals import PORTALS, portal_domains, portal_search
from ..providers.search import is_excluded, web_search
from .common import as_completed_limited, is_aggregator, offer_payload, price_summary
from .offers import collect_urls

log = logging.getLogger("pricescout.alternatives")

PRICE_MODES = {"any", "cheaper", "similar", "premium"}

# Zubehör taucht in Portal-Suchen oft vor dem eigentlichen Produkt auf
ACCESSORY_WORDS = {"case", "cover", "tasche", "hülle", "huelle", "etui", "kabel", "adapter", "ersatz",
                   "ersatzteil", "polster", "ohrpolster", "schutzfolie", "folie", "halterung", "ständer",
                   "staender", "ladegerät", "ladegeraet", "netzteil", "akku", "zubehör", "zubehoer",
                   "aufbewahrung", "skin", "sticker", "bumper"}


def is_accessory(name: str, keywords: str) -> bool:
    """True, wenn der Titel nach Zubehör klingt (und Zubehör nicht gesucht ist)."""
    words = set(tokens(name))
    return bool(words & ACCESSORY_WORDS) and not (set(tokens(keywords)) & ACCESSORY_WORDS)


def price_ok(price: float | None, ref: float | None, mode: str) -> bool:
    if mode == "any" or ref is None:
        return True
    if price is None:
        return False
    if mode == "cheaper":
        return price < ref
    if mode == "similar":
        return 0.7 * ref <= price <= 1.3 * ref
    if mode == "premium":
        return price > ref
    return True


def _same_brand(ident: Identity, name: str, brand: str) -> bool:
    if not ident.brand:
        return False
    b = normalize(ident.brand).strip()
    return bool(b) and (b in normalize(brand) or normalize(name).startswith(b))


async def find_alternatives(ident: Identity, limit: int, excluded: set[str], price_mode: str = "any",
                            other_brands: bool = True, use_firecrawl: bool = True,
                            use_llm: bool = False, portals: list[str] | None = None) -> AsyncIterator[dict]:
    portals = [p for p in (portals or []) if p in PORTALS]
    price_mode = price_mode if price_mode in PRICE_MODES else "any"
    keywords = category_keywords(ident)
    if not keywords:
        yield {"type": "error", "message": "Keine Produktkategorie ableitbar – bitte genaueren Suchbegriff eingeben."}
        return
    yield {"type": "progress", "stage": "category", "message": f"Kategorie: {keywords}", "category": keywords}

    year = dt.date.today().year
    queries = [f"{keywords} kaufen", f"beste {keywords} {year}", f"{keywords} vergleich"]
    if ident.brand and other_brands:
        queries[0] += f" -{ident.brand}"

    llm_names: list[str] = []
    if use_llm:
        try:
            llm_names = await suggest_alternatives(ident.best_query, keywords)
            if llm_names:
                yield {"type": "progress", "stage": "llm", "message": f"KI schlägt {len(llm_names)} Produkte vor"}
        except LLMUnavailable as exc:
            yield {"type": "progress", "stage": "llm", "message": f"KI nicht genutzt: {exc}"}

    seen: set[str] = set()
    results: list[dict] = []

    def accept(p: Product, relevance: float) -> dict | None:
        if not p.name or p.price is None:
            return None
        key = " ".join(sorted(set(tokens(p.name))))[:80]
        if key in seen:
            return None
        if match_score(ident, p) >= 0.7:          # das Originalprodukt selbst
            return None
        if other_brands and _same_brand(ident, p.name, p.brand):
            return None
        if not price_ok(p.price, ident.price, price_mode):
            return None
        seen.add(key)
        d = offer_payload(p, relevance=round(relevance, 3))
        if ident.price and p.price:
            d["price_diff"] = round(p.price - ident.price, 2)
        results.append(d)
        return d

    def relevance(p: Product) -> float:
        text = f"{p.name} {p.category}"
        return similarity(keywords, text)

    # 1) KI-Vorschläge (falls aktiv): je Vorschlag die beste Shopseite prüfen
    async def resolve_named(name: str) -> Product | None:
        hits = await web_search(f"{name} kaufen", 5)
        for h in hits:
            if is_excluded(h["url"], excluded) or is_aggregator(h["url"]):
                continue
            try:
                p = await fetch_product(h["url"], use_firecrawl)
            except Exception as exc:  # noqa: BLE001
                log.debug("Vorschlag nicht ladbar: %s", type(exc).__name__)
                continue
            if p.price is not None and similarity(name, p.name) >= 0.45:
                return p
        return None

    if llm_names:
        async for _, p, _err in as_completed_limited(llm_names, resolve_named):
            if p is not None:
                d = accept(p, 0.9)
                if d:
                    yield {"type": "alternative", "item": d}

    # 2) Preisportale: Kategorie-Suche liefert viele Produkte mit „ab“-Preis
    if portals:
        res = await asyncio.gather(*(portal_search(pt, keywords, use_firecrawl) for pt in portals),
                                   return_exceptions=True)
        for pt, hits in zip(portals, res, strict=True):
            label = PORTALS[pt]["label"]
            if isinstance(hits, BaseException):
                yield {"type": "progress", "stage": "portal", "message": f"{label} nicht erreichbar"}
                continue
            n = 0
            for h in hits:
                if h.price is None or is_accessory(h.name, keywords):
                    continue
                cand = Product(url=h.url, name=h.name, price=h.price, currency="EUR", image=h.image,
                               mpn=h.mpn, shop=label, source=pt, confidence=0.85)
                rel = max(relevance(cand), 0.3)  # Portal-Suche ist bereits kategoriegefiltert
                d = accept(cand, rel)
                if d:
                    d["via"] = label
                    d["offer_count"] = h.offer_count
                    n += 1
                    yield {"type": "alternative", "item": d}
            yield {"type": "progress", "stage": "portal", "message": f"{label}: {n} Kandidaten"}

    # 3) Regelbasierte Websuche
    yield {"type": "progress", "stage": "search", "message": "Suche vergleichbare Produkte …"}
    urls = await collect_urls(queries, limit, excluded | portal_domains(portals), skip={ident.source_url})
    yield {"type": "progress", "stage": "scrape", "message": f"Prüfe {len(urls)} Seiten …", "total": len(urls)}

    done = 0
    async for url, p, err in as_completed_limited(urls, lambda u: fetch_product(u, use_firecrawl)):
        done += 1
        yield {"type": "tick", "done": done, "total": len(urls)}
        if err is not None or p is None:
            continue
        # Kategorieseiten liefern oft eine ItemList mit vielen Produkten
        for item in p.related:
            cand = Product(url=item["url"], name=item["name"], price=item.get("price"),
                           currency=item.get("currency") or p.currency, image=item.get("image", ""),
                           shop=p.shop, source="itemlist", confidence=0.8)
            rel = relevance(cand)
            if rel >= 0.25:
                d = accept(cand, rel)
                if d:
                    yield {"type": "alternative", "item": d}
        if not is_aggregator(url):
            rel = relevance(p)
            if rel >= 0.25:
                d = accept(p, rel)
                if d:
                    yield {"type": "alternative", "item": d}
        if len(results) >= limit * 3:
            break

    await asyncio.sleep(0)
    summary = price_summary(results, ident.price)
    summary["category"] = keywords
    yield {"type": "summary", "summary": summary}
