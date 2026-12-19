"""Preisvergleichsportale: Geizhals und idealo.

Beide Portale liefern auf einer Produktseite die komplette Händlerliste. PriceScout
liest diese regelbasiert aus (strukturierte schema.org-Daten bzw. HTML-Liste) –
ohne KI. Pro Suche werden höchstens zwei Seiten je Portal abgerufen und das
Ergebnis wird zwischengespeichert, um die Portale nicht unnötig zu belasten.

Hinweis: Die Nutzungsbedingungen der Portale können automatisierte Abrufe
einschränken. Die Funktion ist für die private Nutzung gedacht und lässt sich in
den Einstellungen abschalten.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urljoin

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..config import settings
from ..db import db
from ..extract.price import machine_number, normalize_number, parse_price
from ..extract.schema import availability_of, clean_gtin, loads_lenient, text_of, types_of, walk
from ..models import Product
from .fetch import FetchError, fetch_html

log = logging.getLogger("pricescout.portals")

PORTAL_CACHE_TTL = 3 * 3600


@dataclass
class PortalHit:
    """Ein Produkt in der Trefferliste eines Portals."""

    url: str
    name: str
    price: float | None = None
    image: str = ""
    mpn: str = ""
    offer_count: int | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class PortalProduct:
    """Produktseite eines Portals inkl. Händlerangeboten."""

    url: str
    name: str = ""
    brand: str = ""
    gtin: str = ""
    mpn: str = ""
    image: str = ""
    category: str = ""
    offers: list[Product] = field(default_factory=list)


def _host(portal: str) -> str | None:
    c = settings.country.lower()
    if portal == "geizhals":
        return {"de": "geizhals.de", "at": "geizhals.at"}.get(c, "geizhals.eu")
    if portal == "idealo":
        return {"de": "www.idealo.de", "at": "www.idealo.at"}.get(c)
    return None


def _offer_count(text: str) -> int | None:
    m = re.search(r"(\d[\d.]*)\s*Angebot", text or "")
    return int(m.group(1).replace(".", "")) if m else None


# =============================================================== Geizhals
GH_PRODUCT_RE = re.compile(r"-a\d+\.html$")


def parse_geizhals_search(html: str, base: str) -> list[PortalHit]:
    tree = HTMLParser(html)
    hits: dict[str, PortalHit] = {}
    # Galerie- und Listenansicht unterstützen
    for item in tree.css(".galleryview__item, .listview__item, article.productlist__item, .productlist__product"):
        if "disabled" in (item.attributes.get("class") or ""):
            continue
        link = item.css_first("a[class*='name-link'], a.productlist__link, h3 a")
        if link is None:
            continue
        url = urljoin(base, link.attributes.get("href") or "")
        if not GH_PRODUCT_RE.search(url.split("?")[0]):
            continue  # Variantengruppen (-v123.html) überspringen
        price_node = item.css_first(".price, .gh_price")
        img = item.css_first("img")
        mpn = item.css_first("[class*='__mpn']")
        hits.setdefault(url, PortalHit(
            url=url,
            name=(link.attributes.get("title") or link.text(strip=True)).strip(),
            price=parse_price(price_node.text(strip=True))[0] if price_node else None,
            image=(img.attributes.get("src") or "") if img else "",
            mpn=mpn.text(strip=True) if mpn else "",
            offer_count=_offer_count(item.text(separator=" ")),
        ))
    if not hits:  # Fallback: alle Produktlinks
        for a in tree.css("a[href]"):
            url = urljoin(base, a.attributes.get("href") or "")
            name = (a.attributes.get("title") or a.text(strip=True)).strip()
            if GH_PRODUCT_RE.search(url.split("?")[0]) and len(name) > 3:
                hits.setdefault(url, PortalHit(url=url, name=name))
    return list(hits.values())


def parse_geizhals_product(html: str, url: str) -> PortalProduct:
    tree = HTMLParser(html)
    pp = PortalProduct(url=url)
    h1 = tree.css_first("h1")
    pp.name = h1.text(strip=True) if h1 else ""

    # Versandkosten je Händler aus der HTML-Liste
    shipping: dict[str, float] = {}
    for row in tree.css(".offer"):
        m = row.css_first("[data-merchant-name]")
        if m is None:
            continue
        name = m.attributes.get("data-merchant-name") or ""
        extra = row.css_first(".gh_extracost")
        delivery = row.css_first(".offer__delivery")
        if extra is not None:
            val = normalize_number(extra.text(strip=True))
            if val is not None:
                shipping.setdefault(name, val)
        elif delivery is not None and re.search(r"versandkostenfrei|gratis|kostenlos", delivery.text(), re.I):
            shipping.setdefault(name, 0.0)

    # Händlerangebote aus schema.org (Product bzw. ProductGroup.hasVariant)
    variant = None
    for script in tree.css('script[type="application/ld+json"]'):
        data = loads_lenient(script.text(deep=True) or "")
        if data is None:
            continue
        candidates = [n for n in walk(data) if "product" in types_of(n) and n.get("offers")]
        for n in candidates:
            if text_of(n.get("url")).split("?")[0] == url.split("?")[0]:
                variant = n
                break
        if variant is None and candidates:
            variant = candidates[0]
        group = next((n for n in walk(data) if "productgroup" in types_of(n)), None)
        if group is not None:
            pp.brand = text_of(group.get("brand"))
    if variant is None:
        return pp

    pp.name = pp.name or text_of(variant.get("name"))
    pp.brand = pp.brand or text_of(variant.get("brand"))
    pp.gtin = clean_gtin(variant.get("gtin13") or variant.get("gtin"))
    pp.mpn = text_of(variant.get("mpn"))
    img = variant.get("image")
    pp.image = text_of(img[0] if isinstance(img, list) and img else img)
    offers = variant.get("offers") or {}
    raw = offers.get("offers") if isinstance(offers, dict) else offers
    for o in raw if isinstance(raw, list) else [raw]:
        if not isinstance(o, dict):
            continue
        price = machine_number(o.get("price"))
        seller = o.get("seller") or {}
        shop = text_of(seller.get("name") if isinstance(seller, dict) else seller)
        if price is None or not shop:
            continue
        p = Product(
            url=urljoin(url, text_of(o.get("url")) or url), name=pp.name, brand=pp.brand,
            price=price, currency=text_of(o.get("priceCurrency")) or "EUR",
            availability=availability_of(o.get("availability")), gtin=pp.gtin, mpn=pp.mpn,
            image=pp.image, shop=shop, shipping=shipping.get(shop), source="geizhals", confidence=0.9,
        )
        rating = seller.get("aggregateRating") if isinstance(seller, dict) else None
        if isinstance(rating, dict):
            p.rating = machine_number(rating.get("ratingValue"))
        pp.offers.append(p)
    return pp


# ================================================================== idealo
ID_PRODUCT_RE = re.compile(r"/preisvergleich/OffersOfProduct/\d+")


def parse_idealo_search(html: str, base: str) -> list[PortalHit]:
    tree = HTMLParser(html)
    hits: dict[str, PortalHit] = {}
    # Produktbilder tragen den Produktnamen als title – liegen aber nicht immer im Preis-Container
    images = {(i.attributes.get("title") or i.attributes.get("alt") or "").strip(): i.attributes.get("src") or ""
              for i in tree.css('img[data-testid="result-item-image"]')}
    for title in tree.css('[data-testid="product-summary-title"]'):
        link = title.parent
        while link is not None and link.tag != "a":
            link = link.parent
        if link is None:
            continue
        url = urljoin(base, link.attributes.get("href") or "")
        if not ID_PRODUCT_RE.search(url):
            continue
        # Kachel nach oben suchen, bis Preis enthalten ist
        tile, price, img, count = link, None, "", None
        for _ in range(8):
            tile = tile.parent
            if tile is None:
                break
            pnode = tile.css_first('[data-testid="detailed-price-info-price"]')
            if pnode is not None:
                price = parse_price(pnode.text(strip=True))[0]
                count = _offer_count(tile.text(separator=" "))
                inode = tile.css_first("img")
                img = ""
                if inode is not None:
                    cands = [inode.attributes.get(a) or "" for a in ("data-src", "src")]
                    img = next((c for c in cands if c and not c.startswith("data:")), "")
                break
        name = title.text(strip=True)
        img = img or images.get(name, "")
        hits.setdefault(url, PortalHit(url=url, name=name, price=price, image=img,
                                       offer_count=count))
    if not hits:  # Fallback: Produktlinks + Namen aus den Tracking-Daten der Seite
        names: dict[str, str] = {}
        for m in re.finditer(r'\{"id":(\d+),"category":\d+,"name":"([^"]+)"\}', html):
            names[m.group(1)] = m.group(2)
        for a in tree.css("a[href*='OffersOfProduct']"):
            url = urljoin(base, a.attributes.get("href") or "")
            pid = re.search(r"OffersOfProduct/(\d+)", url)
            name = names.get(pid.group(1) if pid else "", "") or a.text(strip=True)
            if name and "i-suggest" not in (a.attributes.get("class") or ""):
                hits.setdefault(url, PortalHit(url=url, name=name))
    return list(hits.values())


def parse_idealo_product(html: str, url: str) -> PortalProduct:
    tree = HTMLParser(html)
    pp = PortalProduct(url=url)
    for script in tree.css('script[type="application/ld+json"]'):
        data = loads_lenient(script.text(deep=True) or "")
        if data is None:
            continue
        for n in walk(data):
            types = types_of(n)
            if "productgroup" in types:
                pp.brand = pp.brand or text_of(n.get("brand"))
            if "product" in types and text_of(n.get("url")).split("?")[0] == url.split("?")[0]:
                pp.name = text_of(n.get("name")) or pp.name
                pp.gtin = clean_gtin(n.get("gtin13") or n.get("gtin") or n.get("sku"))
                img = n.get("image")
                pp.image = text_of(img[0] if isinstance(img, list) and img else img)
    if not pp.name:
        h1 = tree.css_first("h1")
        pp.name = h1.text(strip=True) if h1 else ""

    for row in tree.css("li.productOffers-listItem"):
        shop, price, title = "", None, ""
        raw = row.attributes.get("data-mtrx-click") or ""
        try:
            info = json.loads(raw) if raw else {}
            shop = info.get("shop_name") or ""
            prods = info.get("products") or [{}]
            price = machine_number(prods[0].get("price"))
            title = prods[0].get("name") or ""
        except (ValueError, AttributeError, IndexError):
            info = {}
        pnode = row.css_first(".productOffers-listItemOfferPrice")
        if price is None and pnode is not None:
            price = parse_price(pnode.text(strip=True))[0]
        if not shop:
            logo = row.css_first(".productOffers-listItemOfferShopV2LogoImage, img[alt]")
            shop = (logo.attributes.get("alt") or "").strip() if logo else ""
        if price is None or not shop:
            continue
        tnode = row.css_first(".productOffers-listItemTitleInner")
        title = (tnode.attributes.get("title") or tnode.text(strip=True)) if tnode else title
        shipping = None
        total_node = row.css_first(".productOffers-listItemOfferShippingDetails")
        if total_node is not None:
            total = parse_price(total_node.text(strip=True))[0]
            if total is not None and total >= price:
                shipping = round(total - price, 2)
        link = pnode.attributes.get("href") if pnode is not None else ""
        pp.offers.append(Product(
            url=urljoin(url, link or url), name=title or pp.name, brand=pp.brand, price=price,
            currency="EUR", availability="in_stock", gtin=pp.gtin, image=pp.image, shop=shop,
            shipping=shipping, source="idealo", confidence=0.9,
        ))
    return pp


# ============================================================ Öffentliche API
PORTALS = {
    "geizhals": {
        "label": "Geizhals",
        "search": lambda host, q: f"https://{host}/?fs={quote_plus(q)}&hloc={settings.country.lower()}",
        "parse_search": parse_geizhals_search,
        "parse_product": parse_geizhals_product,
        "search_ok": lambda h: "galleryview" in h or "listview" in h or "productlist" in h,
        "product_ok": lambda h: 'class="offer' in h or "application/ld+json" in h,
    },
    "idealo": {
        "label": "idealo",
        "search": lambda host, q: f"https://{host}/preisvergleich/MainSearchProductCategory.html?q={quote_plus(q)}",
        "parse_search": parse_idealo_search,
        "parse_product": parse_idealo_product,
        "search_ok": lambda h: "OffersOfProduct" in h,
        "product_ok": lambda h: "productOffers-listItem" in h,
    },
}


def portal_domains(enabled: list[str]) -> set[str]:
    """Domains der aktiven Portale (werden in der normalen Shopsuche übersprungen)."""
    out = set()
    for name in enabled:
        host = _host(name)
        if host:
            out.add(host.removeprefix("www."))
    return out


async def portal_search(portal: str, query: str, use_browser: bool = True) -> list[PortalHit]:
    host = _host(portal)
    cfg = PORTALS.get(portal)
    if not host or not cfg or not query.strip():
        return []
    url = cfg["search"](host, query)
    key = db.cache_key("portal-search", portal, url)
    cached = await db.cache_get(key)
    if cached is not None:
        return [PortalHit(**h) for h in cached]
    html, final = await fetch_html(url, use_browser, require=cfg["search_ok"])
    hits = await asyncio.to_thread(cfg["parse_search"], html, final)
    await db.cache_set(key, [h.as_dict() for h in hits], min(settings.cache_ttl_seconds, PORTAL_CACHE_TTL))
    return hits


async def portal_product(portal: str, url: str, use_browser: bool = True) -> PortalProduct:
    cfg = PORTALS[portal]
    key = db.cache_key("portal-product", portal, url)
    cached = await db.cache_get(key, volatile=True)
    if cached is not None:
        offers = [Product(**o) for o in cached.pop("offers")]
        return PortalProduct(offers=offers, **cached)
    html, final = await fetch_html(url, use_browser, require=cfg["product_ok"])
    pp = await asyncio.to_thread(cfg["parse_product"], html, final)
    data = {k: v for k, v in pp.__dict__.items() if k != "offers"}
    data["offers"] = [o.__dict__ for o in pp.offers]
    await db.cache_set(key, data, min(settings.cache_ttl_seconds, PORTAL_CACHE_TTL))
    return pp


__all__ = ["PORTALS", "FetchError", "PortalHit", "PortalProduct", "portal_domains",
           "portal_product", "portal_search"]
