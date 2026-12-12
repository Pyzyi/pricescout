"""Produktextraktion aus HTML – komplett regelbasiert, ohne KI.

Reihenfolge (absteigendes Vertrauen):
1. schema.org JSON-LD  (Product / ProductGroup / Offer / AggregateOffer)
2. schema.org Microdata (itemprop="price" …)
3. OpenGraph / Produkt-Meta-Tags (product:price:amount …)
4. Heuristik über CSS-Klassen/IDs mit „price“
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from ..models import Product
from .price import find_all_prices, machine_number, normalize_currency, normalize_number, parse_price
from .schema import availability_of, clean_gtin, first, image_of, loads_lenient, text_of, types_of, walk

_OLD_PRICE_HINT = re.compile(
    r"(old|strike|uvp|rrp|was|before|regular|crossed|original|compare|list-?price|msrp|"
    r"statt|vorher|unit|grundpreis|base-?price|per-?unit|saving|discount|instalment|monthly|rate)",
    re.I,
)
_PRICE_HINT = re.compile(r"price|preis|prijs|prix|amount|betrag|cost", re.I)


# ------------------------------------------------------------------------ JSON-LD
def _offer_prices(offers: Any) -> list[dict]:
    """Normalisiert Offer/AggregateOffer zu einer Liste {price, currency, availability, low, high}."""
    out: list[dict] = []
    for o in offers if isinstance(offers, list) else [offers]:
        if not isinstance(o, dict):
            continue
        types = types_of(o)
        cur = normalize_currency(text_of(o.get("priceCurrency")))
        avail = availability_of(o.get("availability"))
        if "aggregateoffer" in types:
            low = machine_number(first(o.get("lowPrice")))
            high = machine_number(first(o.get("highPrice")))
            price = machine_number(first(o.get("price"))) or low
            out.append({"price": price, "currency": cur, "availability": avail, "low": low, "high": high})
            if o.get("offers"):
                out.extend(_offer_prices(o["offers"]))
            continue
        price = machine_number(first(o.get("price")))
        if price is None:
            spec = o.get("priceSpecification")
            for sp in spec if isinstance(spec, list) else [spec]:
                if isinstance(sp, dict) and "unitprice" not in text_of(sp.get("priceType")).lower():
                    price = machine_number(first(sp.get("price")))
                    cur = cur or normalize_currency(text_of(sp.get("priceCurrency")))
                    if price is not None:
                        break
        shipping = None
        ship = o.get("shippingDetails")
        if isinstance(ship, list):
            ship = ship[0] if ship else None
        if isinstance(ship, dict):
            rate = ship.get("shippingRate")
            if isinstance(rate, dict):
                shipping = machine_number(first(rate.get("value")))
                if shipping is None and text_of(rate.get("value")) in {"0", "0.0", "0.00"}:
                    shipping = 0.0
        if price is not None:
            out.append({"price": price, "currency": cur, "availability": avail,
                        "low": None, "high": None, "shipping": shipping})
    return out


def _product_from_jsonld(node: dict, url: str) -> Product | None:
    offers = node.get("offers")
    prices = _offer_prices(offers) if offers else []
    # ProductGroup: Varianten durchsuchen
    if not prices and node.get("hasVariant"):
        for var in node["hasVariant"] if isinstance(node["hasVariant"], list) else [node["hasVariant"]]:
            if isinstance(var, dict) and var.get("offers"):
                prices.extend(_offer_prices(var["offers"]))
    name = text_of(node.get("name"))
    if not name and not prices:
        return None
    p = Product(url=url, name=name, source="jsonld")
    p.brand = text_of(node.get("brand")) or text_of(node.get("manufacturer"))
    p.image = image_of(node.get("image"))
    p.gtin = next((g for g in (clean_gtin(node.get(k)) for k in
                   ("gtin13", "gtin", "gtin14", "gtin12", "gtin8", "ean", "isbn")) if g), "")
    p.mpn = text_of(node.get("mpn"))
    p.sku = text_of(node.get("sku"))
    p.category = text_of(node.get("category"))
    rating = node.get("aggregateRating")
    if isinstance(rating, dict):
        p.rating = machine_number(first(rating.get("ratingValue")))
        try:
            p.rating_count = int(float(text_of(rating.get("reviewCount") or rating.get("ratingCount")) or 0)) or None
        except (ValueError, OverflowError):
            p.rating_count = None
    if prices:
        avail_first = sorted(prices, key=lambda x: (x["availability"] == "out_of_stock", x["price"] or 1e12))
        best = avail_first[0]
        p.price = best["price"]
        p.currency = best["currency"]
        p.availability = best["availability"]
        p.shipping = best.get("shipping")
        lows = [x["low"] for x in prices if x.get("low")] + [x["price"] for x in prices if x["price"]]
        highs = [x["high"] for x in prices if x.get("high")] + [x["price"] for x in prices if x["price"]]
        if lows and highs and min(lows) != max(highs):
            p.price_low, p.price_high = min(lows), max(highs)
        p.confidence = 0.95 if p.price else 0.5
    return p


def _crumb_name(e: dict) -> str:
    item = e.get("item")
    if isinstance(item, dict) and item.get("name"):
        return text_of(item["name"])
    return text_of(e.get("name"))


def _extract_jsonld(tree: HTMLParser, url: str) -> tuple[list[Product], list[str], list[dict]]:
    products: list[Product] = []
    breadcrumbs: list[str] = []
    items: list[dict] = []
    for script in tree.css('script[type="application/ld+json"]'):
        data = loads_lenient(script.text(deep=True) or "")
        if data is None:
            continue
        for node in walk(data):
            types = types_of(node)
            if types & {"product", "productgroup", "individualproduct", "productmodel"}:
                prod = _product_from_jsonld(node, url)
                if prod:
                    products.append(prod)
            elif "breadcrumblist" in types and not breadcrumbs:
                elems = node.get("itemListElement") or []
                elems = sorted(
                    [e for e in elems if isinstance(e, dict)],
                    key=lambda e: int(machine_number(first(e.get("position"))) or 0),
                )
                breadcrumbs = [b for b in (_crumb_name(e) for e in elems) if b]
            elif "itemlist" in types:
                for e in node.get("itemListElement") or []:
                    if not isinstance(e, dict):
                        continue
                    item = e.get("item") if isinstance(e.get("item"), dict) else e
                    link = text_of(item.get("url") or e.get("url"))
                    name = text_of(item.get("name") or e.get("name"))
                    if link and name:
                        entry = {"url": urljoin(url, link), "name": name}
                        if item.get("offers"):
                            pr = _offer_prices(item["offers"])
                            if pr:
                                entry["price"] = pr[0]["price"]
                                entry["currency"] = pr[0]["currency"]
                        img = image_of(item.get("image"))
                        if img:
                            entry["image"] = urljoin(url, img)
                        items.append(entry)
    return products, breadcrumbs, items


# ---------------------------------------------------------------------- Microdata
def _attr_or_text(n: Node) -> str:
    for attr in ("content", "value", "data-price", "data-value"):
        v = n.attributes.get(attr)
        if v:
            return v
    return n.text(deep=True, strip=True)


def _extract_microdata(tree: HTMLParser, url: str) -> Product | None:
    scope = tree.css_first('[itemtype*="schema.org/Product"]') or tree.css_first('[itemtype*="schema.org/product"]')
    root = scope or tree.root
    price_node = root.css_first('[itemprop="price"]') or root.css_first('[itemprop="lowPrice"]')
    if price_node is None:
        return None
    raw = _attr_or_text(price_node)
    if price_node.attributes.get("content"):
        value, cur = machine_number(raw), ""
    else:
        value, cur = parse_price(raw)
        value = value if value is not None else normalize_number(raw)
    cur_node = root.css_first('[itemprop="priceCurrency"]')
    if cur_node is not None:
        cur = normalize_currency(_attr_or_text(cur_node), cur)
    if value is None:
        return None
    p = Product(url=url, price=value, currency=cur, source="microdata", confidence=0.85)
    name_node = scope.css_first('[itemprop="name"]') if scope else None
    if name_node is not None:
        p.name = _attr_or_text(name_node)
    for key, attr in (("brand", "brand"), ("gtin", "gtin13"), ("gtin", "gtin"), ("mpn", "mpn"), ("sku", "sku")):
        n = root.css_first(f'[itemprop="{attr}"]')
        if n is not None and not getattr(p, key):
            val = _attr_or_text(n)
            setattr(p, key, clean_gtin(val) if key == "gtin" else val)
    avail = root.css_first('[itemprop="availability"]')
    if avail is not None:
        p.availability = availability_of(avail.attributes.get("href") or _attr_or_text(avail))
    img = root.css_first('[itemprop="image"]')
    if img is not None:
        p.image = img.attributes.get("src") or img.attributes.get("content") or img.attributes.get("href") or ""
    return p


# ---------------------------------------------------------------------- Meta-Tags
def _meta(tree: HTMLParser) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in tree.css("meta"):
        key = (m.attributes.get("property") or m.attributes.get("name") or m.attributes.get("itemprop") or "").lower()
        val = m.attributes.get("content")
        if key and val and key not in out:
            out[key] = val.strip()
    return out


def _from_meta(meta: dict[str, str], url: str) -> Product | None:
    raw = meta.get("product:price:amount") or meta.get("og:price:amount") or meta.get("twitter:data1")
    if not raw:
        return None
    value, cur = machine_number(raw), ""
    if value is None:
        value, cur = parse_price(raw)
    if value is None:
        return None
    cur = normalize_currency(meta.get("product:price:currency") or meta.get("og:price:currency"), cur)
    gtin = clean_gtin(meta.get("product:ean") or meta.get("product:gtin"))
    return Product(url=url, price=value, currency=cur, source="meta", confidence=0.8,
                   brand=meta.get("product:brand", ""), gtin=gtin)


# ---------------------------------------------------------------------- Heuristik
def _heuristic_price(tree: HTMLParser, default_currency: str) -> tuple[float | None, str]:
    candidates: dict[tuple[float, str], float] = {}
    nodes = tree.css('[class*="price" i], [id*="price" i], [class*="preis" i], [data-price], [data-testid*="price" i]')
    for idx, n in enumerate(nodes[:200]):
        ident = " ".join(filter(None, [n.attributes.get("class"), n.attributes.get("id"),
                                       n.attributes.get("data-testid")]))
        if _OLD_PRICE_HINT.search(ident or ""):
            continue
        if n.tag in {"del", "s", "strike"} or (n.parent is not None and n.parent.tag in {"del", "s"}):
            continue
        txt = n.attributes.get("data-price") or n.text(deep=True, strip=True)
        if not txt or len(txt) > 120:
            continue
        for value, cur in find_all_prices(txt)[:1]:
            weight = 1.0 / (1 + idx * 0.05)
            if _PRICE_HINT.search(ident or ""):
                weight += 0.5
            key = (value, cur or default_currency)
            candidates[key] = candidates.get(key, 0.0) + weight
    if not candidates:
        return None, ""
    (value, cur), _ = max(candidates.items(), key=lambda kv: kv[1])
    return value, cur


# -------------------------------------------------------------------- Öffentliche API
def shop_name(url: str, meta: dict[str, str] | None = None) -> str:
    if meta and meta.get("og:site_name"):
        return meta["og:site_name"][:60]
    host = urlsplit(url).hostname or ""
    return host.removeprefix("www.").removeprefix("m.")


def extract_product(html: str, url: str, default_currency: str = "EUR") -> Product:
    """Extrahiert das Hauptprodukt einer Seite. Liefert immer ein Product
    (ggf. ohne Preis, confidence=0)."""
    tree = HTMLParser(html or "")
    meta = _meta(tree)
    products, breadcrumbs, items = _extract_jsonld(tree, url)

    best: Product | None = None
    if products:
        # Bevorzugt: Produkt mit Preis und Namen, das zur og:title passt
        og = (meta.get("og:title") or "").lower()
        products.sort(key=lambda p: (p.price is not None, bool(p.name),
                                     bool(og) and p.name.lower()[:20] in og), reverse=True)
        best = products[0]
    if best is None or best.price is None:
        micro = _extract_microdata(tree, url)
        if micro and micro.price is not None:
            best = _merge(best, micro)
    if best is None or best.price is None:
        mp = _from_meta(meta, url)
        if mp:
            best = _merge(best, mp)
    if best is None or best.price is None:
        value, cur = _heuristic_price(tree, default_currency)
        if value is not None:
            best = _merge(best, Product(url=url, price=value, currency=cur, source="heuristic", confidence=0.45))
    if best is None:
        best = Product(url=url)

    # Fehlende Felder aus Meta/Titel ergänzen
    if not best.name:
        h1 = tree.css_first("h1")
        best.name = (meta.get("og:title") or (h1.text(strip=True) if h1 else "")
                     or (tree.css_first("title").text(strip=True) if tree.css_first("title") else ""))
    best.name = re.sub(r"\s+", " ", best.name).strip()[:300]
    if not best.image:
        best.image = meta.get("og:image") or meta.get("twitter:image") or ""
    if best.image:
        best.image = urljoin(url, best.image)
    if not best.brand:
        best.brand = meta.get("product:brand") or meta.get("og:brand") or ""
    if not best.category and breadcrumbs:
        # Letzter Breadcrumb ist oft das Produkt selbst
        crumbs = [b for b in breadcrumbs if b.lower() not in {"home", "startseite", "start"}]
        if crumbs and best.name and crumbs[-1].lower() in best.name.lower():
            crumbs = crumbs[:-1]
        best.category = " > ".join(crumbs[-3:])
    if best.price is not None and not best.currency:
        best.currency = default_currency
    if best.availability == "":
        best.availability = "unknown"
    best.shop = shop_name(url, meta)
    best.related = items[:40]
    return best


def _merge(base: Product | None, new: Product) -> Product:
    if base is None:
        return new
    for field_name in ("price", "currency", "availability", "source", "confidence"):
        setattr(base, field_name, getattr(new, field_name))
    for field_name in ("name", "brand", "gtin", "mpn", "sku", "image"):
        if not getattr(base, field_name) and getattr(new, field_name):
            setattr(base, field_name, getattr(new, field_name))
    return base
