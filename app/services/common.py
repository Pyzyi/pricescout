"""Gemeinsame Bausteine der Such-Services."""
from __future__ import annotations

import asyncio
import re
import statistics
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from typing import TypeVar

from ..config import settings
from ..models import Product
from ..providers.search import domain_of

T = TypeVar("T")

AGGREGATOR_DOMAINS = {
    "idealo.de", "idealo.at", "geizhals.de", "geizhals.at", "geizhals.eu", "guenstiger.de",
    "billiger.de", "preis.de", "check24.de", "preisvergleich.de", "toppreise.ch", "pricerunner.com",
    "pricespy.co.uk", "google.com", "shopping.google.com", "kelkoo.de", "ladenzeile.de",
}

_global_semaphore: asyncio.Semaphore | None = None


def global_semaphore() -> asyncio.Semaphore:
    """Obergrenze über alle gleichzeitigen Suchen (schont NAS und Zielseiten)."""
    global _global_semaphore
    if _global_semaphore is None:
        _global_semaphore = asyncio.Semaphore(settings.max_concurrency * 2)
    return _global_semaphore


def is_aggregator(url: str) -> bool:
    d = domain_of(url)
    return any(d == a or d.endswith("." + a) for a in AGGREGATOR_DOMAINS)


async def as_completed_limited(items: Iterable[T], worker: Callable[[T], Awaitable]) -> AsyncIterator:
    """Führt worker parallel aus und liefert Ergebnisse in Fertig-Reihenfolge.
    Begrenzung je Suche (MAX_CONCURRENCY) und zusätzlich global, damit eine einzelne
    langsame Suche andere nicht vollständig blockiert."""
    local = asyncio.Semaphore(settings.max_concurrency)
    shared = global_semaphore()

    async def run(item: T):
        async with local, shared:
            try:
                return item, await worker(item), None
            except Exception as exc:  # einzelne Fehler dürfen die Suche nicht abbrechen
                return item, None, exc

    tasks = [asyncio.create_task(run(i)) for i in items]
    try:
        for fut in asyncio.as_completed(tasks):
            yield await fut
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()


async def merge_streams(*gens: AsyncIterator[dict]) -> AsyncIterator[dict]:
    """Führt mehrere Ereignis-Streams parallel zusammen (Reihenfolge nach Eintreffen)."""
    queue: asyncio.Queue = asyncio.Queue()
    done = object()

    async def pump(gen: AsyncIterator[dict]) -> None:
        try:
            async for item in gen:
                await queue.put(item)
        except Exception as exc:  # noqa: BLE001 – ein Teil-Stream darf die Suche nicht abbrechen
            await queue.put({"type": "progress", "stage": "warn",
                             "message": f"Teilsuche fehlgeschlagen ({type(exc).__name__})"})
        finally:
            await queue.put(done)

    tasks = [asyncio.create_task(pump(g)) for g in gens]
    remaining = len(tasks)
    try:
        while remaining:
            item = await queue.get()
            if item is done:
                remaining -= 1
            else:
                yield item
    finally:
        for t in tasks:
            t.cancel()


def shop_key(o: dict) -> str:
    """Normalisierter Shopname zum Zusammenführen von Duplikaten (Portal vs. Direktabruf)."""
    s = (o.get("shop") or o.get("domain") or "").lower()
    s = re.sub(r"^(www\.|m\.)", "", s)
    s = re.sub(r"\.(de|at|ch|com|eu|net|shop)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s)


def offer_payload(p: Product, **extra) -> dict:
    d = p.to_dict()
    d["domain"] = domain_of(p.url)
    d["aggregator"] = is_aggregator(p.url)
    d["total"] = round(p.price + p.shipping, 2) if p.price is not None and p.shipping else p.price
    d.update(extra)
    return d


def cost(o: dict) -> float:
    """Vergleichspreis: Preis inkl. Versand, sofern die Versandkosten bekannt sind."""
    return o["total"] if o.get("total") is not None else o["price"]


def price_summary(offers: list[dict], reference: float | None = None) -> dict:
    """Statistik über Shop-Angebote (ohne Preisvergleichsportale), Basis: cost()."""
    shop = [o for o in offers if not o.get("aggregator") and o.get("price") is not None and not o.get("uncertain")]
    if not shop:
        shop = [o for o in offers if o.get("price") is not None]
    if not shop:
        return {"count": 0}
    in_stock = [o for o in shop if o.get("availability") != "out_of_stock"] or shop
    prices = sorted(cost(o) for o in in_stock)
    cheapest = min(in_stock, key=cost)
    priciest = max(in_stock, key=cost)
    out = {
        "count": len(shop),
        "min": prices[0],
        "max": prices[-1],
        "median": round(statistics.median(prices), 2),
        "avg": round(statistics.fmean(prices), 2),
        "spread": round(prices[-1] - prices[0], 2),
        "spread_pct": round((prices[-1] - prices[0]) / prices[-1] * 100, 1) if prices[-1] else 0,
        "currency": cheapest.get("currency") or settings.currency,
        "cheapest": {"shop": cheapest.get("shop"), "url": cheapest.get("url"), "price": cost(cheapest)},
        "priciest": {"shop": priciest.get("shop"), "url": priciest.get("url"), "price": cost(priciest)},
    }
    if reference:
        out["reference"] = reference
        out["saving"] = round(reference - prices[0], 2)
    return out
