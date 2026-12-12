"""Browser-Dienst (Firecrawl playwright-service) und Renderer-Auswahl."""
import dataclasses

import httpx
import orjson
import pytest
import respx

from app import security
from app.providers import browser as browser_mod
from app.providers import firecrawl as firecrawl_mod
from app.providers import render as render_mod
from app.providers.browser import Browser, BrowserError
from app.providers.errors import RenderError

BROWSER = "http://browser.test"
PAGE = "https://shop.example/produkt"
HTML = "<html><head><title>Produkt</title></head><body>" + "x" * 2000 + "</body></html>"


@pytest.fixture
def svc(monkeypatch):
    """Frischer Browser-Client mit aktivierter Dienst-URL."""
    monkeypatch.setattr(browser_mod, "settings",
                        dataclasses.replace(browser_mod.settings, browser_url=BROWSER))
    b = Browser()
    monkeypatch.setattr(render_mod, "_BACKENDS", (b, firecrawl_mod.firecrawl))
    return b


def _ok(**extra):
    body = {"content": HTML, "pageStatusCode": 200, "contentType": "text/html", "url": PAGE}
    body.update(extra)
    return httpx.Response(200, json=body)


async def test_scrape_success_sends_expected_payload(svc):
    with respx.mock() as router:
        route = router.post(f"{BROWSER}/scrape").mock(return_value=_ok())
        html, final = await svc.scrape(PAGE)
    assert html == HTML and final == PAGE
    sent = orjson.loads(route.calls.last.request.content)
    assert sent["url"] == PAGE
    assert sent["timeout"] == browser_mod.settings.browser_timeout * 1000
    assert sent["headers"]["Accept-Language"].startswith("de-DE")


@pytest.mark.parametrize("resp, msg", [
    (httpx.Response(200, json={"content": "", "pageStatusCode": 404, "pageError": "Not Found"}), "404"),
    (httpx.Response(200, json={"content": "", "pageStatusCode": 403,
                               "pageError": "Blocked insecure target URL"}), "403"),
    (httpx.Response(200, json={"content": HTML, "pageStatusCode": None}), "nicht geladen"),
    (httpx.Response(200, json={"content": 5, "pageStatusCode": 200}), "Leere"),
    (httpx.Response(200, json=["kein", "objekt"]), "Ungültige"),
    (httpx.Response(200, content=b"<html>kein json"), "Ungültige"),
    (httpx.Response(500, json={"error": "An error occurred"}), "500"),
])
async def test_scrape_errors(svc, resp, msg):
    with respx.mock() as router:
        router.post(f"{BROWSER}/scrape").mock(return_value=resp)
        with pytest.raises(BrowserError, match=msg):
            await svc.scrape(PAGE)
    assert svc.available   # Seitenfehler lösen den Circuit-Breaker nicht aus


async def test_unreachable_service_trips_circuit_breaker(svc):
    with respx.mock() as router:
        router.post(f"{BROWSER}/scrape").mock(side_effect=httpx.ConnectError("refused"))
        with pytest.raises(BrowserError, match="nicht erreichbar"):
            await svc.scrape(PAGE)
    assert not svc.available


async def test_oversized_response_is_rejected(svc, monkeypatch):
    monkeypatch.setattr(browser_mod, "MAX_RESPONSE_BYTES", 1000)
    with respx.mock() as router:
        router.post(f"{BROWSER}/scrape").mock(return_value=_ok())
        with pytest.raises(BrowserError, match="größer"):
            await svc.scrape(PAGE)


async def test_render_rejects_internal_final_url(svc, monkeypatch):
    """Weiterleitung im Browser auf ein internes Ziel: Ergebnis wird verworfen."""
    monkeypatch.setattr(security, "settings",
                        dataclasses.replace(security.settings, allow_private_urls=False))
    with respx.mock() as router:
        router.post(f"{BROWSER}/scrape").mock(return_value=_ok(url="http://192.168.1.1/admin"))
        with pytest.raises(RenderError, match="Interne Adressen"):
            await render_mod.render(PAGE)


async def test_render_uses_browser_and_reports_unavailable(svc, monkeypatch):
    with respx.mock() as router:
        router.post(f"{BROWSER}/scrape").mock(return_value=_ok())
        assert render_mod.renderer_available()
        html, final = await render_mod.render(PAGE)
    assert html == HTML and final == PAGE

    monkeypatch.setattr(browser_mod, "settings", dataclasses.replace(browser_mod.settings, browser_url="off"))
    assert not render_mod.renderer_available()   # Firecrawl ist in den Tests aus
    with pytest.raises(RenderError, match="kein Browser-Dienst"):
        await render_mod.render(PAGE)


async def test_fetch_product_falls_back_to_browser(svc, monkeypatch):
    """Direkter Abruf liefert keine Preise (JS-Shop) -> gerendertes HTML wird ausgewertet."""
    from app.providers import fetch

    rendered = ('<html><head><script type="application/ld+json">{"@type":"Product","name":"Testprodukt",'
                '"offers":{"@type":"Offer","price":"49.90","priceCurrency":"EUR"}}</script></head>'
                "<body>" + "y" * 2000 + "</body></html>")
    url = PAGE + "?js=1"
    with respx.mock() as router:
        router.get(url).mock(return_value=httpx.Response(200, html="<html><body>" + "z" * 2000 + "</body></html>"))
        scrape = router.post(f"{BROWSER}/scrape").mock(return_value=_ok(content=rendered, url=url))
        product = await fetch.fetch_product(url, use_browser=True)
    assert scrape.called
    assert product.price == 49.90 and product.name == "Testprodukt"


async def test_health(svc, monkeypatch):
    monkeypatch.setattr(browser_mod, "HEALTH_TTL", 0.0)
    with respx.mock() as router:
        router.get(f"{BROWSER}/health").mock(return_value=httpx.Response(200, json={"status": "healthy"}))
        assert await svc.health()
        router.get(f"{BROWSER}/health").mock(return_value=httpx.Response(503, json={"status": "unhealthy"}))
        assert not await svc.health()
        router.get(f"{BROWSER}/health").mock(side_effect=httpx.ConnectError("refused"))
        assert not await svc.health()


async def test_health_is_cached(svc):
    """/health nutzt Chromium – mehrere offene Tabs dürfen den Dienst nicht ständig belasten."""
    with respx.mock() as router:
        route = router.get(f"{BROWSER}/health").mock(return_value=httpx.Response(200, json={"status": "healthy"}))
        assert await svc.health() and await svc.health()
    assert route.call_count == 1


def test_legacy_setting_is_migrated():
    from app.db import db

    db._exec("DELETE FROM settings WHERE key IN ('use_firecrawl', 'use_browser')")
    db._exec("INSERT INTO settings(key, value) VALUES('use_firecrawl', 'false')")
    assert db.get_settings_sync()["use_browser"] is False
    db._exec("INSERT INTO settings(key, value) VALUES('use_browser', 'true')")
    assert db.get_settings_sync()["use_browser"] is True     # neuer Schlüssel hat Vorrang
    assert "use_firecrawl" not in db.get_settings_sync()
    db._exec("DELETE FROM settings WHERE key IN ('use_firecrawl', 'use_browser')")
