from app.identify import gtin_valid, looks_like_url
from app.matching import category_keywords, match_score, model_numbers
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
