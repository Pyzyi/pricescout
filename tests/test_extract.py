import pytest

from app.extract.price import normalize_number, parse_price
from app.extract.product import extract_product

from . import fixtures as fx


@pytest.mark.parametrize("raw,expected", [
    ("1.299,99", 1299.99), ("1,299.99", 1299.99), ("19,99", 19.99), ("19.99", 19.99),
    ("1.299", 1299.0), ("1299", 1299.0), ("49,-", 49.0), ("1 299,00", 1299.0),
    ("2’499.00", 2499.0), ("0", None), ("abc", None), ("", None),
])
def test_normalize_number(raw, expected):
    assert normalize_number(raw) == expected


@pytest.mark.parametrize("text,value,cur", [
    ("nur 1.299,00 € inkl. MwSt.", 1299.0, "EUR"),
    ("€ 19,99", 19.99, "EUR"),
    ("EUR 5.49", 5.49, "EUR"),
    ("CHF 129.90", 129.9, "CHF"),
    ("$1,099.00", 1099.0, "USD"),
    ("£ 89", 89.0, "GBP"),
])
def test_parse_price(text, value, cur):
    assert parse_price(text) == (value, cur)


def test_jsonld_product():
    p = extract_product(fx.JSONLD_PRODUCT, "https://shop-a.test/p/xm5")
    assert p.name == "Sony WH-1000XM5 Kabelloser Kopfhörer"
    assert p.brand == "Sony"
    assert p.price == 299.0 and p.currency == "EUR"
    assert p.gtin == "4548736132610"
    assert p.availability == "in_stock"
    assert p.shipping == 0.0
    assert p.image == "https://shop-a.test/img/xm5.jpg"
    assert p.category.endswith("Kopfhörer")
    assert p.rating == 4.7 and p.rating_count == 1234
    assert p.shop == "Shop A"
    assert p.source == "jsonld" and p.confidence > 0.9


def test_aggregate_offer():
    p = extract_product(fx.AGGREGATE, "https://vergleich.test/p/1")
    assert p.price == 269.99
    assert (p.price_low, p.price_high) == (269.99, 379.0)


def test_microdata():
    p = extract_product(fx.MICRODATA, "https://shop-b.test/gsr")
    assert p.price == 189.9 and p.currency == "EUR"
    assert p.name.startswith("Bosch Professional")
    assert p.availability == "out_of_stock"
    assert p.source == "microdata"


def test_meta_tags():
    p = extract_product(fx.META_ONLY, "https://shop-c.test/hue")
    assert p.price == 44.95 and p.source == "meta"
    assert p.name.startswith("Philips Hue")
    assert p.image == "https://cdn.shop-c.test/hue.jpg"


def test_heuristic_ignores_old_and_unit_prices():
    p = extract_product(fx.HEURISTIC, "https://shop-d.test/mx")
    assert p.price == 99.9
    assert p.source == "heuristic"
    assert p.name == "Logitech MX Master 3S Maus"


def test_itemlist_related():
    p = extract_product(fx.CATEGORY_ITEMLIST, "https://shop-e.test/kopfhoerer")
    names = [r["name"] for r in p.related]
    assert "Sennheiser Momentum 4 Wireless Kopfhörer" in names
    assert p.related[0]["url"] == "https://shop-e.test/p/bose-qc-ultra"
    assert p.related[0]["price"] == 349.0


def test_broken_html_does_not_crash():
    p = extract_product("<html><script type='application/ld+json'>{broken,,}</script>", "https://x.test/")
    assert p.price is None


def test_price_regex_is_linear():
    """Lange Ziffernfolgen dürfen den Parser nicht ausbremsen (ReDoS)."""
    import time

    from app.extract.price import find_all_prices
    t = time.perf_counter()
    parse_price("1" * 50_000)
    find_all_prices(("9" * 5000 + " € ") * 20)
    parse_price("€ " + "1.000" * 10_000)
    assert time.perf_counter() - t < 0.5


@pytest.mark.parametrize("raw, expected", [
    ("12.99", 12.99), ("0.299", 0.3), ("12.990", 12.99), (1299, 1299.0), (19.9, 19.9),
    ("1.299,00", 1299.0), ("", None), (True, None), ("1e999", None),
])
def test_machine_number(raw, expected):
    from app.extract.price import machine_number
    assert machine_number(raw) == expected


def test_hostile_jsonld_does_not_crash():
    html = """<script type="application/ld+json">{"@type": 1, "name": "x"}</script>
    <script type="application/ld+json">{"@type":"Product","name":"Y","offers":{"price":"5.00","priceCurrency":"EUR"},
    "aggregateRating":{"ratingValue":"4.5","reviewCount":"1e999"}}</script>"""
    p = extract_product(html, "https://shop.test/p")
    assert p.name == "Y" and p.price == 5.0 and p.rating_count is None


def test_latin1_page_is_decoded():
    from app.providers.fetch import _decode_html
    raw = '<meta charset="iso-8859-1"><h1>Kopfhörer</h1>'.encode("latin-1")
    assert "Kopfhörer" in _decode_html(raw, None)
    assert "Kopfhörer" in _decode_html("Kopfhörer".encode(), None)
