"""Eine Beobachtung erheben: aktueller Preis + Verfügbarkeit für einen Alarm (ohne Preis-Cache)."""
from __future__ import annotations

import asyncio
from typing import Any

from ..db import db, fresh_fetch
from ..matching import specs_conflict
from ..models import Identity
from ..providers.fetch import FetchError, fetch_product
from ..security import UnsafeURLError
from ..services.common import cost
from ..services.offers import find_offers
from .rules import Observation

URL_TIMEOUT = 90
PRODUCT_TIMEOUT = 150
IDENTITY_FIELDS = ("query", "name", "brand", "gtin", "mpn", "category", "image")


class ObserveError(Exception):
    """Fester, unbedenklicher Fehlertext (keine URLs)."""


def identity_from(d: dict[str, Any]) -> Identity:
    return Identity(**{k: str(d.get(k) or "") for k in IDENTITY_FIELDS}, method="watch")


async def _observe_url(url: str, use_browser: bool) -> Observation:
    try:
        p = await fetch_product(url, use_browser)
    except UnsafeURLError:
        raise ObserveError("Adresse nicht erlaubt") from None
    except FetchError:
        raise ObserveError("Seite nicht erreichbar") from None
    price = p.price + p.shipping if p.price is not None and p.shipping else p.price
    return Observation(price=price, currency=p.currency, avail=p.availability or "unknown",
                       shop=p.shop, url=url, name=p.name)


async def _observe_product(ident: Identity, s: dict[str, Any], use_browser: bool) -> Observation:
    limit = int(s.get("max_results") or 12)
    excluded = {d.strip().lower().removeprefix("www.") for d in (s.get("exclude_domains") or "").split(",")
                if d.strip()}
    portals = [p for p in ("geizhals", "idealo") if s.get(f"portal_{p}", True)]
    ref = ident.best_query
    offers: list[dict] = []
    gen = find_offers(ident, limit, excluded, use_browser, portals)
    try:
        async with asyncio.timeout(PRODUCT_TIMEOUT):
            async for ev in gen:
                if ev.get("type") != "offer":
                    continue
                o = ev["offer"]
                # Nur sichere Treffer echter Shops; andere Varianten (z. B. 2 TB statt 4 TB) verwerfen
                if o.get("uncertain") or o.get("aggregator") or o.get("price") is None:
                    continue
                if o.get("name") and specs_conflict(ref, o["name"]):
                    continue
                offers.append(o)
    except TimeoutError:
        if not offers:
            raise ObserveError("Zeitlimit erreicht") from None
    finally:
        await gen.aclose()
    if not offers:
        raise ObserveError("Keine passenden Angebote gefunden")
    available = [o for o in offers if o.get("availability") != "out_of_stock"]
    if not available:
        return Observation(price=None, currency=offers[0].get("currency") or "", avail="out_of_stock")
    best = min(available, key=cost)
    avail = best.get("availability") or "unknown"
    if avail not in ("in_stock", "preorder", "out_of_stock"):
        # Mindestens ein Shop meldet ausdrücklich „lieferbar“ -> gilt als lieferbar
        avail = "in_stock" if any(o.get("availability") == "in_stock" for o in available) else "unknown"
    return Observation(price=cost(best), currency=best.get("currency") or "", avail=avail,
                       shop=best.get("shop") or best.get("domain") or "", url=best.get("url") or "",
                       name=best.get("name") or "")


async def observe(watch: dict[str, Any]) -> Observation:
    s = await db.get_settings()
    use_browser = bool(s.get("use_browser", True))
    token = fresh_fetch.set(True)   # Preis-Caches überspringen; Ergebnisse werden trotzdem gecacht
    try:
        if watch["kind"] == "url":
            async with asyncio.timeout(URL_TIMEOUT):
                return await _observe_url(watch["url"], use_browser)
        return await _observe_product(identity_from(watch["identity"]), s, use_browser)
    except TimeoutError:
        raise ObserveError("Zeitlimit erreicht") from None
    finally:
        fresh_fetch.reset(token)
