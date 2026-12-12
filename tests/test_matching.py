import pytest

from app.identify import gtin_valid, looks_like_url
from app.matching import (
    category_keywords,
    match_score,
    model_numbers,
    relaxed_queries,
    search_text,
    specs,
    specs_conflict,
)
from app.models import Identity, Product


def ident(**kw):
    return Identity(**{"method": "text", **kw})


def test_gtin_match_wins():
    i = ident(name="Irgendwas", gtin="4548736132610")
    assert match_score(i, Product(url="u", name="Anderer Titel", gtin="4548736132610")) == 1.0
    assert match_score(i, Product(url="u", name="Irgendwas", gtin="4006381333931")) < 0.1


def test_same_product_different_titles():
    i = ident(name="Sony WH-1000XM5 Kabelloser Kopfhörer", brand="Sony")
    p = Product(url="u", name="SONY WH1000XM5 Noise Cancelling Bluetooth Kopfhörer, schwarz", brand="Sony")
    assert match_score(i, p) >= 0.6


def test_different_model_rejected():
    i = ident(name="Sony WH-1000XM5", brand="Sony")
    p = Product(url="u", name="Sony WH-1000XM4 Kopfhörer", brand="Sony")
    assert match_score(i, p) < 0.6


def test_storage_variant_penalized():
    i = ident(name="Apple iPhone 15 128GB")
    same = match_score(i, Product(url="u", name="Apple iPhone 15 128GB Schwarz"))
    other = match_score(i, Product(url="u", name="Apple iPhone 15 256GB Schwarz"))
    assert same > other


HDD = "Seagate IronWolf NAS 4 TB CMR, Festplatte"


@pytest.mark.parametrize("title, url, ok", [
    ("Seagate IronWolf NAS HDD +Rescue 4TB, SATA 6Gb/s (ST4000VN006)", "u", True),
    ("Seagate IronWolf 4TB, 3.5 Zoll, SATA (ST4000VN006)", "u", True),           # ohne „NAS/CMR/Festplatte“
    ("Seagate IronWolf NAS 4000GB, 5400 rpm, 256 MB Cache", "u", True),          # 4000 GB = 4 TB, Cache stört nicht
    ("Seagate IronWolf NAS HDD 2TB, SATA 6Gb/s (ST2000VN003)", "u", False),      # andere Kapazität
    ("Seagate IronWolf 8 TB NAS", "u", False),
    ("Seagate IronWolf NAS Festplatte", "https://shop.test/seagate-ironwolf-2tb-st2000vn003.html", False),
    ("Seagate IronWolf Pro 4TB", "u", False),                                    # andere Produktlinie
    ("WD Red Plus 4TB", "u", False),
])
def test_capacity_variants(title, url, ok):
    """Regression: Suche nach 4 TB lieferte überwiegend 2-TB-Platten („4 TB“ mit Leerzeichen)."""
    assert (match_score(ident(name=HDD), Product(url=url, name=title)) >= 0.6) is ok


def test_wrong_variants_are_dropped_not_just_uncertain():
    i = ident(name=HDD)
    assert match_score(i, Product(url="u", name="Seagate IronWolf NAS HDD 2TB")) < 0.45
    assert match_score(ident(name="Apple iPhone 15 128GB"), Product(url="u", name="Apple iPhone 14 128GB")) < 0.45
    assert match_score(ident(name="Apple iPhone 15 128GB"), Product(url="u", name="Apple iPhone 15 Pro 128GB")) < 0.6
    assert match_score(ident(name="Samsung 990 Pro 2TB"), Product(url="u", name="Samsung 990 EVO 2TB")) < 0.6
    assert match_score(ident(name="Samsung 990 Pro 2TB"), Product(url="u", name="Samsung SSD 990 PRO 2TB, M.2")) >= 0.6


def test_year_is_not_a_model_number():
    i = ident(name="Sony WH-1000XM5 (2022)")
    assert match_score(i, Product(url="u", name="Sony WH-1000XM5 Kopfhörer, 30 Std Akku")) >= 0.6


def test_specs():
    assert specs("4 TB") == specs("4TB") == specs("4000GB") == {"byte": {4000.0}}
    assert specs("SATA 6Gb/s") == {}                         # Datenrate, keine Kapazität
    assert specs("3,5 Zoll") == {"inch": {3.5}}
    assert not specs_conflict("4 TB", "4TB 256MB Cache")      # Zusatzangabe
    assert not specs_conflict("4 TB", "IronWolf NAS")         # Titel ohne Angabe
    assert specs_conflict("4 TB", "2TB 256MB Cache")


def test_query_cleanup_and_relaxation():
    assert search_text(HDD) == "Seagate IronWolf NAS 4TB CMR Festplatte"
    assert search_text("Hantel 2,5 kg, rot") == "Hantel 2,5kg rot"
    assert relaxed_queries(HDD) == ["Seagate IronWolf NAS 4TB CMR", "Seagate IronWolf NAS 4TB"]
    assert relaxed_queries("Sony WH-1000XM5") == []


def test_model_numbers():
    assert "wh1000xm5" in model_numbers("Sony WH-1000XM5 schwarz")
    assert "128gb" not in model_numbers("iPhone 15 128GB")


def test_category_keywords():
    assert category_keywords(ident(name="X", category="Audio > Kopfhörer")) == "Kopfhörer"
    kw = category_keywords(ident(name="Sony WH-1000XM5 Kabelloser Kopfhörer", brand="Sony"))
    assert "sony" not in kw and "kopfhorer" in kw


def test_gtin_checksum():
    assert gtin_valid("4006381333931")
    assert not gtin_valid("4006381333932")
    assert gtin_valid("96385074")


def test_url_detection():
    assert looks_like_url("https://shop.test/p/1")
    assert looks_like_url("shop.de/produkt")
    assert not looks_like_url("Sony WH-1000XM5")
