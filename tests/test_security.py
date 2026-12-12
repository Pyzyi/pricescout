import dataclasses

import pytest

from app import security
from app.security import UnsafeURLError, assert_public_url, clean_url


def test_clean_url_strips_tracking():
    u = clean_url("Shop.TEST/p/1?utm_source=x&id=5&gclid=abc&fbclid=1#frag")
    assert u == "https://shop.test/p/1?id=5"


@pytest.fixture
def strict(monkeypatch):
    monkeypatch.setattr(security, "settings", dataclasses.replace(security.settings, allow_private_urls=False))


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/admin", "http://localhost:8080", "http://192.168.1.1/", "http://10.0.0.5",
    "http://[::1]/", "http://169.254.169.254/latest/meta-data", "http://router.lan/", "ftp://example.com",
    "http://user:pw@example.com/",
])
async def test_ssrf_blocked(strict, url):
    with pytest.raises(UnsafeURLError):
        await assert_public_url(url)


def test_rate_limiter():
    rl = security.RateLimiter(3)
    assert all(rl.allow("a") for _ in range(3))
    assert not rl.allow("a")
    assert rl.allow("b")


async def test_redirect_to_internal_is_blocked(strict):
    """Ein öffentlicher Server darf nicht per Redirect auf interne Adressen umleiten (SSRF)."""
    import httpx
    import respx

    from app.providers.fetch import safe_get_bytes

    with respx.mock() as router:
        router.get("http://93.184.215.14/bild.png").mock(
            return_value=httpx.Response(302, headers={"location": "http://127.0.0.1:2375/containers/json"}))
        with pytest.raises(UnsafeURLError):
            await safe_get_bytes("http://93.184.215.14/bild.png", 1000)


@pytest.mark.parametrize("ip, private", [
    ("8.8.8.8", False), ("2a00:1450:4001::200e", False),
    ("100.100.100.100", True),        # CGNAT / Tailscale
    ("::ffff:127.0.0.1", True),       # IPv4-mapped
    ("64:ff9b::a00:1", True),         # NAT64 mit 10.0.0.1
    ("2002:c0a8:101::1", True),       # 6to4 mit 192.168.1.1
    ("fe80::1%eth0", True), ("0.0.0.0", True), ("224.0.0.1", True),
])
def test_ip_classification(ip, private):
    assert security._ip_is_private(ip) is private


def test_foreign_schemes_are_not_rewritten():
    assert clean_url("ftp://example.com/x").startswith("ftp://")
    assert clean_url("example.com/x") == "https://example.com/x"


async def test_public_client_pins_connection_to_public_ip(strict, monkeypatch):
    """DNS-Rebinding: die Prüfung muss beim Verbindungsaufbau selbst greifen."""
    import httpcore

    from app.providers import http

    monkeypatch.setattr(http, "settings", security.settings)
    client = http.get_public_client()
    backend = client._transport._pool._network_backend
    assert isinstance(backend, http.PublicOnlyBackend)
    for host in ("127.0.0.1", "localhost", "10.1.2.3"):
        with pytest.raises(httpcore.ConnectError):
            await backend.connect_tcp(host, 80)
    await http.close_client()


def test_csrf_cross_site_post_is_rejected():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        r = c.put("/api/settings", json={"history_enabled": False}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        r = c.post("/api/search", data={"mode": "offers", "query": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
        r = c.put("/api/settings", json={"history_enabled": False}, headers={"Origin": "http://testserver"})
        assert r.status_code == 200
