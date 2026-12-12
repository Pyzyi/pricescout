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
