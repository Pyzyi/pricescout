"""End-to-End-Tests der API mit gemockter Suche und gemockten Shops."""
import io

import httpx
import orjson
import pytest
import respx
from fastapi.testclient import TestClient

from app.db import db
from app.main import app

from . import fixtures as fx

GTIN = "4548736132610"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def sse_events(text: str) -> list[dict]:
    return [orjson.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]


def test_health_and_headers(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    r = client.get("/")
    assert r.status_code == 200
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"


def test_settings_roundtrip_and_secret_never_returned(client):
    r = client.put("/api/settings", json={"history_enabled": True, "max_results": 5})
    assert r.json()["history_enabled"] is True
    r = client.put("/api/settings/secret", json={"openrouter_api_key": "sk-or-geheim"})
    assert r.json()["openrouter_api_key_set"] is True
    s = client.get("/api/settings").json()
    assert "sk-or-geheim" not in orjson.dumps(s).decode()
    assert s["openrouter_api_key_set"] is True
    raw = db._exec("SELECT value FROM settings WHERE key='openrouter_api_key'")[0][0]
    assert "sk-or-geheim" not in raw  # verschlüsselt gespeichert
    client.delete("/api/data")
    s = client.get("/api/settings").json()
    assert s["openrouter_api_key_set"] is False and s["history_enabled"] is False


def test_settings_validation(client):
    assert client.put("/api/settings", json={"max_results": 1000}).status_code == 422
    assert client.put("/api/settings", json={"openrouter_model": "x; rm -rf"}).status_code == 422


def test_search_requires_input(client):
    assert client.post("/api/search", data={"mode": "offers", "query": ""}).status_code == 400
    assert client.post("/api/search", data={"mode": "nope", "query": "x"}).status_code == 400


def _mock_world(router: respx.Router):
    results = {"results": [
        {"url": "https://shop-b.test/xm5", "title": "Sony WH-1000XM5", "content": ""},
        {"url": "https://shop-c.test/sony-xm5", "title": "Sony XM5", "content": ""},
        {"url": "https://shop-d.test/xm4", "title": "Sony WH-1000XM4", "content": ""},
        {"url": "https://www.youtube.com/watch?v=1", "title": "Review", "content": ""},
        {"url": "https://shop-e.test/kopfhoerer", "title": "Kopfhörer", "content": ""},
    ]}
    router.get(url__startswith="http://searxng.test/search").mock(return_value=httpx.Response(200, json=results))
    html = {"content-type": "text/html; charset=utf-8"}
    router.get("https://shop-a.test/p/xm5").mock(return_value=httpx.Response(200, text=fx.JSONLD_PRODUCT, headers=html))
    router.get("https://shop-b.test/xm5").mock(return_value=httpx.Response(
        200, text=fx.shop_page("Sony WH-1000XM5 Over-Ear", "279.00", GTIN), headers=html))
    router.get("https://shop-c.test/sony-xm5").mock(return_value=httpx.Response(
        200, text=fx.shop_page("Sony WH-1000XM5 Kopfhörer schwarz", "329.90"), headers=html))
    router.get("https://shop-d.test/xm4").mock(return_value=httpx.Response(
        200, text=fx.shop_page("Sony WH-1000XM4 Kopfhörer", "199.00"), headers=html))
    router.get("https://shop-e.test/kopfhoerer").mock(return_value=httpx.Response(200, text=fx.CATEGORY_ITEMLIST, headers=html))


def test_offers_flow(client):
    client.delete("/api/cache")
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        _mock_world(router)
        r = client.post("/api/search", data={"mode": "offers", "query": "https://shop-a.test/p/xm5"})
    assert r.status_code == 200
    events = sse_events(r.text)
    types = [e["type"] for e in events]
    assert types[0] == "progress" and types[-1] == "done"
    ident = next(e for e in events if e["type"] == "identity")["identity"]
    assert ident["gtin"] == GTIN and ident["method"] == "url"
    offers = [e["offer"] for e in events if e["type"] == "offer"]
    urls = {o["url"] for o in offers if not o["uncertain"]}
    assert "https://shop-b.test/xm5" in urls          # gleiche GTIN
    assert "https://shop-c.test/sony-xm5" in urls     # gleicher Name
    assert "https://shop-d.test/xm4" not in urls       # anderes Modell
    assert not any("youtube" in o["url"] for o in offers)
    summary = next(e for e in events if e["type"] == "summary")["summary"]
    assert summary["min"] == 279.0 and summary["max"] == 329.9
    assert summary["cheapest"]["url"] == "https://shop-b.test/xm5"
    assert summary["saving"] == 20.0


def test_alternatives_flow(client):
    client.delete("/api/cache")
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        _mock_world(router)
        r = client.post("/api/search", data={"mode": "alternatives", "query": "https://shop-a.test/p/xm5",
                                             "price_mode": "cheaper", "other_brands": "true"})
    events = sse_events(r.text)
    alts = [e["item"] for e in events if e["type"] == "alternative"]
    names = [a["name"] for a in alts]
    assert any("Sennheiser" in n for n in names)
    assert not any("Bose" in n for n in names)        # teurer als Original -> gefiltert
    assert not any(n.lower().startswith("sony") for n in names)


def test_barcode_image(client):
    zxingcpp = pytest.importorskip("zxingcpp")
    from PIL import Image
    barcode = zxingcpp.create_barcode("4006381333931", zxingcpp.BarcodeFormat.EAN13)
    img = zxingcpp.write_barcode_to_image(barcode, scale=4)
    pil = Image.fromarray(img.__array__() if hasattr(img, "__array__") else img).convert("RGB")
    framed = Image.new("RGB", (pil.width + 80, pil.height + 80), "white")
    framed.paste(pil, (40, 40))
    buf = io.BytesIO()
    framed.save(buf, format="PNG")
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        router.get(url__startswith="http://searxng.test/search").mock(return_value=httpx.Response(200, json={"results": []}))
        r = client.post("/api/search", data={"mode": "offers"},
                        files={"image": ("code.png", buf.getvalue(), "image/png")})
    ident = next(e for e in sse_events(r.text) if e["type"] == "identity")["identity"]
    assert ident["gtin"] == "4006381333931" and ident["method"] == "barcode"


def test_upload_too_large(client):
    big = b"0" * (9 * 1024 * 1024)
    r = client.post("/api/search", data={"mode": "offers"}, files={"image": ("x.jpg", big, "image/jpeg")})
    assert r.status_code == 413


def test_unexpected_error_still_ends_stream(client, monkeypatch):
    """Ein interner Fehler muss als Fehlermeldung ankommen – der Stream endet sauber."""
    from app import main

    async def boom(**_):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(main, "identify", boom)
    events = sse_events(client.post("/api/search", data={"mode": "offers", "query": "x"}).text)
    assert [e["type"] for e in events][-2:] == ["error", "done"]
    assert "kaputt" not in events[-2]["message"]  # keine internen Details an den Client


def test_pixel_bomb_is_rejected(client):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("1", (8000, 6000)).save(buf, "PNG")  # 48 MP, aber nur wenige KB groß
    r = client.post("/api/search", data={"mode": "offers"},
                    files={"image": ("x.png", buf.getvalue(), "image/png")})
    events = sse_events(r.text)
    assert any(e["type"] == "error" and "Pixel" in e["message"] for e in events)
