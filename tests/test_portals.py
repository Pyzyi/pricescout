"""Preisportale: Parser (synthetische Seiten) und Einbindung in die Suche."""
import httpx
import respx
from fastapi.testclient import TestClient

from app.main import app
from app.models import Identity
from app.providers.portals import (
    PortalHit,
    parse_geizhals_product,
    parse_geizhals_search,
    parse_idealo_product,
    parse_idealo_search,
)
from app.services.alternatives import is_accessory
from app.services.common import shop_key
from app.services.offers import best_portal_hit

from . import fixtures as fx
from .test_api import _mock_world, sse_events

GH = "https://geizhals.de"
ID = "https://www.idealo.de"


def test_geizhals_search():
    hits = parse_geizhals_search(fx.GH_SEARCH, GH + "/?fs=x")
    urls = [h.url for h in hits]
    assert urls[0] == GH + "/sony-wh-1000xm5-schwarz-a2771234.html"
    assert not any("-v99" in u for u in urls)          # Variantengruppe übersprungen
    xm5 = hits[0]
    assert xm5.price == 269.0 and xm5.offer_count == 42 and xm5.mpn == "WH1000XM5B.CE7"


def test_geizhals_product():
    url = GH + "/sony-wh-1000xm5-schwarz-a2771234.html"
    pp = parse_geizhals_product(fx.GH_PRODUCT, url)
    assert pp.brand == "Sony" and pp.gtin == "4548736132610"
    by_shop = {o.shop: o for o in pp.offers}
    assert set(by_shop) == {"Elektro Alpha", "Technik Beta", "shop-b"}
    assert by_shop["Elektro Alpha"].shipping == 4.99 and by_shop["Elektro Alpha"].rating == 4.6
    assert by_shop["Technik Beta"].shipping == 0.0
    assert by_shop["Elektro Alpha"].url == GH + "/redir/1"


def test_idealo_search_and_product():
    hits = parse_idealo_search(fx.ID_SEARCH, ID + "/preisvergleich/MainSearchProductCategory.html?q=x")
    assert len(hits) == 1
    h = hits[0]
    assert h.price == 264.0 and h.offer_count == 37 and h.image == "https://idealo.test/xm5.jpg"
    pp = parse_idealo_product(fx.ID_PRODUCT, h.url)
    assert pp.brand == "Sony" and pp.name == "Sony WH-1000XM5"
    by_shop = {o.shop: o for o in pp.offers}
    assert by_shop["Gamma Store"].price == 264.0 and by_shop["Gamma Store"].shipping == 4.99
    assert by_shop["Delta Markt"].shipping == 0.0
    assert by_shop["Elektro Alpha"].shipping is None


def test_best_hit_and_helpers():
    hits = parse_geizhals_search(fx.GH_SEARCH, GH)
    hit, score = best_portal_hit(Identity(query="x", name="Sony WH-1000XM5", brand="Sony"), hits)
    assert hit is not None and "wh-1000xm5" in hit.url and score >= 0.6
    hit, _ = best_portal_hit(Identity(query="x", name="Völlig anderes Produkt Z9"), hits)
    assert hit is None
    # Variante: die 2-TB-Platte mit mehr Händlern darf die 4-TB-Platte nicht verdrängen
    hdd = [PortalHit(url="https://p.test/2", name="Seagate IronWolf NAS HDD 2TB, SATA 6Gb/s (ST2000VN003)",
                     offer_count=80),
           PortalHit(url="https://p.test/4", name="Seagate IronWolf NAS HDD +Rescue 4TB, SATA 6Gb/s (ST4000VN006)",
                     offer_count=40)]
    hit, _ = best_portal_hit(Identity(query="x", name="Seagate IronWolf NAS 4 TB CMR, Festplatte"), hdd)
    assert hit is not None and hit.url.endswith("/4")
    assert is_accessory("Sony Tasche für WH-1000XM5", "kopfhörer")
    assert not is_accessory("Sony Tasche", "tasche")
    assert shop_key({"shop": "www.Elektro-Alpha.de"}) == shop_key({"shop": "Elektro Alpha"})


def _mock_portals(router: respx.Router):
    html = {"content-type": "text/html; charset=utf-8"}
    router.get(url__startswith=GH + "/?fs=").mock(return_value=httpx.Response(200, text=fx.GH_SEARCH, headers=html))
    router.get(GH + "/sony-wh-1000xm5-schwarz-a2771234.html").mock(
        return_value=httpx.Response(200, text=fx.GH_PRODUCT, headers=html))
    router.get(url__startswith=ID + "/preisvergleich/MainSearch").mock(
        return_value=httpx.Response(200, text=fx.ID_SEARCH, headers=html))
    router.get(url__startswith=ID + "/preisvergleich/OffersOfProduct/").mock(
        return_value=httpx.Response(200, text=fx.ID_PRODUCT, headers=html))


def test_offers_flow_with_portals():
    with TestClient(app) as client:
        client.delete("/api/cache")
        client.put("/api/settings", json={"portal_geizhals": True, "portal_idealo": True})
        with respx.mock(assert_all_called=False) as router:
            router.route(host="testserver").pass_through()
            _mock_world(router)
            _mock_portals(router)
            r = client.post("/api/search", data={"mode": "offers", "query": "https://shop-a.test/p/xm5"})
    events = sse_events(r.text)
    offers = [e["offer"] for e in events if e["type"] == "offer"]
    shops = [o["shop"] for o in offers]
    assert len(shops) == len({shop_key(o) for o in offers})     # keine Shop-Dubletten
    assert {"Elektro Alpha", "Technik Beta", "Gamma Store", "Delta Markt"} <= set(shops)
    via = {o["shop"]: o.get("via") for o in offers}
    assert via["Technik Beta"] == "Geizhals" and via["Gamma Store"] == "idealo"
    summary = next(e for e in events if e["type"] == "summary")["summary"]
    assert summary["min"] == 268.99                 # 264,00 € + 4,99 € Versand (Gamma Store)
    assert summary["cheapest"]["shop"] == "Gamma Store"


def test_portals_can_be_disabled():
    with TestClient(app) as client:
        client.delete("/api/cache")
        client.put("/api/settings", json={"portal_geizhals": False, "portal_idealo": False})
        with respx.mock(assert_all_called=False) as router:
            router.route(host="testserver").pass_through()
            _mock_world(router)
            gh = router.get(url__startswith=GH).mock(return_value=httpx.Response(500))
            r = client.post("/api/search", data={"mode": "offers", "query": "https://shop-a.test/p/xm5"})
        client.put("/api/settings", json={"portal_geizhals": True, "portal_idealo": True})
    assert not gh.called
    assert not any(o["offer"].get("via") for o in sse_events(r.text) if o["type"] == "offer")


def test_alternatives_use_portal_candidates():
    with TestClient(app) as client:
        client.delete("/api/cache")
        with respx.mock(assert_all_called=False) as router:
            router.route(host="testserver").pass_through()
            _mock_world(router)
            _mock_portals(router)
            r = client.post("/api/search", data={"mode": "alternatives", "query": "https://shop-a.test/p/xm5",
                                                 "price_mode": "any", "other_brands": "true"})
    alts = [e["item"] for e in sse_events(r.text) if e["type"] == "alternative"]
    names = [a["name"] for a in alts]
    assert "JBL Tour One M2 Kopfhörer" in names
    assert not any("Tasche" in n for n in names)              # Zubehör gefiltert
    assert not any(n.lower().startswith("sony") for n in names)
    jbl = next(a for a in alts if a["name"].startswith("JBL"))
    assert jbl["via"] == "Geizhals" and jbl["offer_count"] == 25
