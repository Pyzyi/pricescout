"""Tests der Preisalarme: Regeln/Hysterese, Kanäle (Escaping, Validierung, keine Token-Lecks),
Outbox (Wiederholung, Ruhezeiten), Scheduler-Ablauf, Telegram-Verknüpfung und API."""
import datetime as dt
import logging
import time

import httpx
import orjson
import pytest
import respx
from fastapi.testclient import TestClient

from app.alerts import channels, outbox, scheduler, store, telegram
from app.alerts.messages import Message, clean_text, safe_link
from app.alerts.rules import Observation, Rules, evaluate
from app.db import db, fresh_fetch
from app.main import app

TOKEN = "123456789:AAEhBOweik6ad9r_QXmZqLmz6ZWbxYQwqEo"
API = f"https://api.telegram.org/bot{TOKEN}"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
async def _clean():
    await db.wipe_all()
    yield


def obs(price, avail="in_stock", **kw):
    return Observation(price=price, currency="EUR", avail=avail, shop=kw.get("shop", "Shop A"),
                       url=kw.get("url", "https://shop.example/p"))


def run(rules, states_obs):
    """Wendet mehrere Beobachtungen nacheinander an, liefert Ereignisarten je Schritt."""
    state, out = {}, []
    for i, o in enumerate(states_obs):
        res = evaluate(rules, state, o, None if o else "Seite nicht erreichbar", 1000 + i)
        state = res.state
        out.append([e.kind for e in res.events])
    return state, out


# ------------------------------------------------------------------ Regeln
def test_target_price_hysteresis():
    rules = Rules(target_price=100)
    _, ev = run(rules, [obs(120), obs(99), obs(98.5), obs(97), obs(101), obs(99), obs(103), obs(99)])
    # erst bei Unterschreiten, kein Spam bei −0,5 %, erneut bei ≥ 1 %, Reset erst ≥ 2 % über Ziel
    assert ev == [[], ["target"], [], ["target_again"], [], [], [], ["target"]]


def test_price_swinging_around_target_notifies_once():
    _, ev = run(Rules(target_price=100), [obs(99.99), obs(100.01), obs(99.99), obs(100.01), obs(99.99)])
    assert sum(len(e) for e in ev) == 1


def test_target_already_reached_on_first_check():
    _, ev = run(Rules(target_price=100), [obs(80)])
    assert ev == [["target"]]


def test_back_in_stock_only_after_known_out_of_stock():
    rules = Rules(notify_stock=True)
    oos = obs(None, "out_of_stock")
    _, ev = run(rules, [obs(50), oos, oos, obs(50, "unknown"), obs(50, "in_stock")])
    assert ev == [[], [], [], [], ["stock"]]
    # einzelnes „ausverkauft“ (schwankendes Angebot) zählt nicht
    _, ev = run(rules, [obs(50), oos, obs(50), oos, obs(50)])
    assert ev == [[], [], [], [], []]
    _, ev = run(rules, [obs(50, "unknown"), obs(50, "in_stock")])
    assert ev == [[], []]


def test_out_of_stock_resets_target_and_combines_events():
    rules = Rules(target_price=100, notify_stock=True)
    _, ev = run(rules, [obs(90), obs(90, "out_of_stock"), obs(90, "out_of_stock"), obs(90)])
    assert ev == [["target"], [], [], ["stock", "target"]]


def test_drop_pct_and_new_low():
    rules = Rules(drop_pct=10, notify_low=True)
    _, ev = run(rules, [obs(100), obs(95), obs(94.9), obs(89), obs(85), obs(90)])
    assert ev == [[], ["low"], [], ["drop", "low"], ["low"], []]


def test_new_low_in_small_steps_eventually_notifies():
    _, ev = run(Rules(notify_low=True), [obs(100), obs(99.5), obs(99.2), obs(98.9), obs(98.7)])
    assert ev == [[], [], [], ["low"], []]


def test_unknown_interrupts_out_of_stock_sequence():
    oos = obs(None, "out_of_stock")
    state, _ = run(Rules(), [obs(50), oos, obs(50, "unknown"), oos])
    assert state.get("known_avail") == "in_stock"


def test_errors_notify_once_and_recover():
    _, ev = run(Rules(), [obs(10), None, None, None, None, obs(10)])
    assert ev == [[], [], [], ["error"], [], ["recovered"]]


def test_missing_price_is_error_but_out_of_stock_is_valid():
    res = evaluate(Rules(), {}, obs(None, "unknown"), None, 1)
    assert not res.ok and res.state["last_error"] == "Kein Preis gefunden"
    res = evaluate(Rules(), {}, obs(None, "out_of_stock"), None, 1)
    assert res.ok


def test_implausible_drop_needs_confirmation():
    rules = Rules(target_price=50)
    state, _ = run(rules, [obs(500)])
    res = evaluate(rules, state, obs(5), None, 2)
    assert res.recheck and not res.events and res.state["price"] == 500
    res = evaluate(rules, res.state, obs(5), None, 3)
    assert [e.kind for e in res.events] == ["target"]


def test_currency_change_resets_baseline():
    rules = Rules(drop_pct=10)
    state, _ = run(rules, [obs(100)])
    res = evaluate(rules, state, Observation(price=50, currency="CHF", avail="in_stock"), None, 2)
    assert not res.events and res.state["baseline"] == 50


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -5, 0, 1e12])
def test_invalid_prices_rejected(bad):
    assert not evaluate(Rules(), {}, obs(bad), None, 1).ok


# ------------------------------------------------------------------ Nachrichten & Kanäle
def test_message_sanitizing_and_telegram_html():
    msg = Message(title="<b>Hack</b>\u202e gpj.exe", lines=["Preis <script>&", "x" * 2000],
                  url='https://shop.example/a"onmouseover=')
    assert "\u202e" not in msg.title and msg.url == ""
    html = channels.telegram_html(msg)
    assert "<script>" not in html and "&lt;script&gt;" in html and "<b>&lt;b&gt;" in html
    assert len(html) < 4096
    assert safe_link("javascript:alert(1)") == "" and safe_link("https://u:p@x.de/") == ""
    assert clean_text("a\x00b\x1bc", 10) == "a b c"


@pytest.mark.parametrize("url", [
    "https://discord.com.evil.tld/api/webhooks/1/abc",
    "https://discord.com@evil.tld/api/webhooks/1/abc",
    "https://evil.tld/https://discord.com/api/webhooks/1/abc",
    "https://discord.com:8443/api/webhooks/1/abc",
    "http://discord.com/api/webhooks/1/abc",
    "https://discord.com/api/webhooks/1/abc?x=1",
    "https://discord.com/api/webhooks/1/abc/../../x",
    "https://DISCORD.com\\@evil/api/webhooks/1/abc",
    "https://disc\nord.com/api/webhooks/1/abc",
    "https://discord.com/api/webhooks/\uff11/abc",
    "https://discord.com/api/webhooks/1/a\tbc",
])
def test_discord_validation_rejects_bypasses(url):
    with pytest.raises(ValueError):
        channels.validate_discord(url)


def test_discord_validation_accepts_real_url():
    u = "https://discord.com/api/webhooks/123456789012345678/abc_DEF-ghi"
    assert channels.validate_discord(u) == u


@pytest.mark.parametrize("url", ["ftp://ntfy.lan", "https://u:p@ntfy.lan", "https://ntfy.lan/?a=1",
                                 "https://ntfy.lan/#x", "https://nt fy.lan"])
def test_base_url_validation(url):
    with pytest.raises(ValueError):
        channels.validate_base_url(url)


@respx.mock
async def test_telegram_token_never_leaks(caplog):
    await db.set_secret("telegram_bot_token", TOKEN)
    await db.set_secret("telegram_chat_id", "42")
    respx.post(f"{API}/sendMessage").mock(side_effect=httpx.ConnectError(f"boom {API}/sendMessage"))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(channels.NotifyError) as ei:
        await channels.send("telegram", Message(title="t"), {"notify_telegram": True})
    assert TOKEN not in ei.value.message and ei.value.__cause__ is None and ei.value.__suppress_context__
    assert TOKEN not in caplog.text


@respx.mock
async def test_telegram_send_payload_and_errors():
    await db.set_secret("telegram_bot_token", TOKEN)
    await db.set_secret("telegram_chat_id", "42")
    route = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    await channels.send("telegram", Message(title="T & <x>", url="https://a.de/x"), {})
    body = orjson.loads(route.calls[0].request.content)
    assert body["chat_id"] == 42 and body["parse_mode"] == "HTML" and "T &amp; &lt;x&gt;" in body["text"]
    route.mock(return_value=httpx.Response(429, json={"ok": False, "error_code": 429,
                                                      "parameters": {"retry_after": 99999}}))
    with pytest.raises(channels.NotifyError) as ei:
        await channels.send("telegram", Message(title="t"), {})
    assert ei.value.retry_after == channels.MAX_RETRY_AFTER
    route.mock(return_value=httpx.Response(403, json={"ok": False, "error_code": 403}))
    with pytest.raises(channels.NotifyError) as ei:
        await channels.send("telegram", Message(title="t"), {})
    assert ei.value.permanent


@respx.mock
async def test_ntfy_gotify_discord_payloads():
    await db.set_secret("ntfy_topic", "preise_42")
    await db.set_secret("ntfy_token", "tk_abc")
    await db.set_secret("gotify_token", "AbC.def")
    await db.set_secret("discord_webhook", "https://discord.com/api/webhooks/1/abc")
    n = respx.post("http://ntfy.lan:8080/").mock(return_value=httpx.Response(200, json={}))
    g = respx.post("http://gotify.lan/message").mock(return_value=httpx.Response(200, json={}))
    d = respx.post("https://discord.com/api/webhooks/1/abc").mock(return_value=httpx.Response(204))
    s = {"ntfy_url": "http://ntfy.lan:8080", "gotify_url": "http://gotify.lan"}
    msg = Message(title="Zielpreis erreicht: Größe", lines=["Jetzt 9,99 €"], url="https://a.de/p", priority="high")
    for c in ("ntfy", "gotify", "discord"):
        await channels.send(c, msg, s)
    nb = orjson.loads(n.calls[0].request.content)
    assert nb["topic"] == "preise_42" and nb["click"] == "https://a.de/p" and nb["priority"] == 4
    assert n.calls[0].request.headers["authorization"] == "Bearer tk_abc"
    assert g.calls[0].request.headers["x-gotify-key"] == "AbC.def"
    db_ = orjson.loads(d.calls[0].request.content)
    assert db_["allowed_mentions"] == {"parse": []}


# ------------------------------------------------------------------ Outbox
def test_quiet_hours(monkeypatch):
    tz = outbox._tz()
    night = dt.datetime(2026, 1, 10, 23, 30, tzinfo=tz).timestamp()
    day = dt.datetime(2026, 1, 10, 12, 0, tzinfo=tz).timestamp()
    s = {"quiet_enabled": True, "quiet_start": "22:00", "quiet_end": "07:00"}
    end = outbox.quiet_until(s, night)
    assert dt.datetime.fromtimestamp(end, tz).hour == 7
    assert outbox.quiet_until(s, day) is None
    assert outbox.quiet_until({**s, "quiet_enabled": False}, night) is None


async def _queue(channel="ntfy", wid=None):
    now = int(time.time())
    await db.transaction(lambda c: store.enqueue_sync(c, wid, channel, Message(title="T"), now))


@respx.mock
async def test_outbox_retries_then_sends():
    await db.update_settings({"notify_ntfy": True, "ntfy_url": "http://ntfy.lan"})
    await db.set_secret("ntfy_topic", "t1")
    route = respx.post("http://ntfy.lan/").mock(return_value=httpx.Response(503))
    await _queue()
    assert await outbox.deliver_due() == 0
    item = (await store.outbox_log())[0]
    assert item["status"] == "pending" and item["attempts"] == 1
    # während des Versands abgestürzt („sending“): zählt als Versuch und wird später wieder aufgenommen
    await db.run("UPDATE outbox SET status='sending', next_attempt=0")
    route.mock(return_value=httpx.Response(503))
    await outbox.deliver_due(int(time.time()) + 31)
    assert (await store.outbox_log())[0]["attempts"] == 2
    route.mock(return_value=httpx.Response(200, json={}))
    assert await outbox.deliver_due(int(time.time()) + 200) == 1
    assert (await store.outbox_log())[0]["status"] == "sent"


@respx.mock
async def test_outbox_permanent_failure_and_disabled_channel():
    await db.update_settings({"notify_ntfy": True, "ntfy_url": "http://ntfy.lan"})
    await db.set_secret("ntfy_topic", "t1")
    respx.post("http://ntfy.lan/").mock(return_value=httpx.Response(401))
    await _queue()
    await _queue("gotify")
    await outbox.deliver_due()
    statuses = {i["channel"]: (i["status"], i["error"]) for i in await store.outbox_log()}
    assert statuses["ntfy"][0] == "failed" and "Token" in statuses["ntfy"][1]
    assert statuses["gotify"] == ("failed", "Kanal deaktiviert")


# ------------------------------------------------------------------ Scheduler-Ablauf
async def test_check_flow_with_lease_history_and_outbox(monkeypatch):
    await db.update_settings({"notify_telegram": True})
    w = await store.create("Testprodukt", "url", "https://shop.example/p", {}, {"target_price": 100}, 60)
    prices = iter([120.0, 95.0])

    async def fake_observe(watch):
        assert fresh_fetch.get() is False   # Kontextvariable gehört observe(), nicht dem Aufrufer
        return obs(next(prices))

    monkeypatch.setattr(scheduler, "observe", fake_observe)
    for _ in range(2):
        claimed = await store.claim_due(int(time.time()) + 10**6, 5, 300)
        assert [c["id"] for c in claimed] == [w["id"]]
        assert await store.claim_due(int(time.time()) + 10**6, 5, 300) == []   # Lease hält
        await scheduler.check_one(claimed[0])
    got = await store.get(w["id"])
    assert got["state"]["price"] == 95.0 and got["next_check"] > time.time() + 3000
    assert [p["price"] for p in await store.history(w["id"])] == [120.0, 95.0]
    log = await store.outbox_log()
    assert len(log) == 1 and log[0]["channel"] == "telegram" and log[0]["title"].startswith("Zielpreis")


async def test_deleted_watch_is_not_resurrected(monkeypatch):
    await db.update_settings({"notify_telegram": True})
    w = await store.create("X", "url", "https://shop.example/p", {}, {"target_price": 100}, 60)
    (claimed,) = await store.claim_due(int(time.time()) + 1, 5, 300)

    async def fake_observe(watch):
        await store.delete(watch["id"])   # Löschung während der Prüfung
        return obs(50)

    monkeypatch.setattr(scheduler, "observe", fake_observe)
    await scheduler.check_one(claimed)
    assert await store.get(w["id"]) is None
    assert await store.outbox_log() == [] and await store.history(w["id"]) == []


def test_next_delay_backoff():
    assert 3240 <= scheduler.next_delay(60, 0, True, False) <= 3960
    assert scheduler.next_delay(60, 1, False, False) <= 330
    assert scheduler.next_delay(60, 3, False, False) <= 3960
    assert scheduler.next_delay(60, 10, False, False) <= 86400 * 1.1
    assert scheduler.next_delay(1440, 0, False, True) <= 330
    assert scheduler.next_delay(60, 1, False, False, "product") >= 900 * 0.9


async def test_expired_lease_cannot_write_twice(monkeypatch):
    w = await store.create("X", "url", "https://a.de/", {}, {}, 60)
    (first,) = await store.claim_due(int(time.time()) + 1, 5, 300)
    # Lease abgelaufen -> zweite Reservierung; die erste (veraltete) Prüfung darf nichts mehr schreiben
    (second,) = await store.claim_due(int(time.time()) + 10_000, 5, 300)
    assert first["lease"] != second["lease"]
    assert await store.finish(w["id"], first["lease"], {"price": 1}, 0, None, []) is False
    assert await store.finish(w["id"], second["lease"], {"price": 2}, 0, None, []) is True
    assert (await store.get(w["id"]))["state"]["price"] == 2
    assert await store.claim_due(int(time.time()) + 10_000, 5, 300, exclude={w["id"]}) == []


async def test_interval_floor_enforced():
    w = await store.create("X", "product", "", {"query": "x"}, {}, 15)
    assert w["interval_min"] >= 60
    w = await store.create("Y", "url", "https://a.de/", {}, {}, 1)
    assert w["interval_min"] >= 15


# ------------------------------------------------------------------ Telegram-Verknüpfung
def _upd(uid, text, chat_id=777, chat_type="private", date=None):
    return {"update_id": uid, "message": {"date": date or int(time.time()), "text": text,
                                          "chat": {"id": chat_id, "type": chat_type}}}


@respx.mock
async def test_telegram_link_flow():
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    await db.set_secret("telegram_bot_token", TOKEN)
    url, _ = await telegram.create_link("PriceScoutBot")
    code = url.rsplit("=", 1)[1]
    assert url.startswith("https://t.me/PriceScoutBot?start=")
    assert code not in (await db.get_secret("telegram_link"))   # nur der Hash wird gespeichert
    await telegram.handle_update(TOKEN, _upd(1, "/start falsch-falsch"), True)
    await telegram.handle_update(TOKEN, _upd(2, f"/start {code}", chat_type="group"), True)
    await telegram.handle_update(TOKEN, _upd(3, f"/start {code}", date=1), True)
    assert not await db.get_secret("telegram_chat_id")
    await telegram.handle_update(TOKEN, _upd(4, f"/start {code}"), True)
    assert await db.get_secret("telegram_chat_id") == "777"
    await telegram.handle_update(TOKEN, _upd(5, f"/start {code}", chat_id=999), True)   # Code verbraucht
    assert await db.get_secret("telegram_chat_id") == "777"


@respx.mock
async def test_telegram_commands_only_for_linked_chat():
    route = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    await db.set_secret("telegram_chat_id", "777")
    await telegram.handle_update(TOKEN, _upd(1, "/liste", chat_id=666), True)
    assert route.call_count == 0
    await telegram.handle_update(TOKEN, _upd(2, "/liste"), True)
    assert route.call_count == 1 and orjson.loads(route.calls[0].request.content)["chat_id"] == 777


# ------------------------------------------------------------------ API
def test_api_watch_crud_and_validation(client):
    r = client.post("/api/watches", json={"name": "Platte", "kind": "url", "url": "https://shop.example/p",
                                          "rules": {"target_price": 99.5}, "interval_min": 60})
    assert r.status_code == 201, r.text
    wid = r.json()["id"]
    assert client.get("/api/watches").json()["watches"][0]["name"] == "Platte"
    bad = [
        {"name": "x", "kind": "url", "url": "file:///etc/passwd"},
        {"name": "x", "kind": "url", "url": "https://a.de", "rules": {"target_price": -1}},
        {"name": "x", "kind": "url", "url": "https://a.de", "interval_min": 7},
        {"name": "x", "kind": "url", "url": "https://a.de", "evil": 1},
        {"name": "", "kind": "url", "url": "https://a.de"},
    ]
    for b in bad:
        assert client.post("/api/watches", json=b).status_code in (400, 422), b
    r = client.patch(f"/api/watches/{wid}", json={"enabled": False, "rules": {"target_price": 80}})
    assert r.json()["enabled"] is False and r.json()["rules"]["target_price"] == 80
    assert client.post(f"/api/watches/{wid}/check").status_code == 409   # pausiert
    client.patch(f"/api/watches/{wid}", json={"enabled": True})
    assert client.post(f"/api/watches/{wid}/check").status_code == 202
    r = client.patch(f"/api/watches/{wid}", json={"rules": {"drop_pct": 5}})
    assert r.json()["rules"]["target_price"] == 80 and r.json()["rules"]["drop_pct"] == 5
    assert client.get(f"/api/watches/{wid}/history").json() == {"points": []}
    assert client.delete(f"/api/watches/{wid}").status_code == 200
    assert client.delete(f"/api/watches/{wid}").status_code == 404


def test_api_product_watch(client):
    r = client.post("/api/watches", json={"name": "IronWolf 4 TB", "kind": "product", "interval_min": 60,
                                          "identity": {"name": "Seagate IronWolf 4TB", "gtin": "8719706002080",
                                                       "image": "javascript:x", "price": 1}})
    assert r.status_code == 201
    ident = r.json()["identity"]
    assert ident["gtin"] == "8719706002080" and ident["image"] == "" and "price" not in ident


def test_api_watch_limit(client, monkeypatch):
    from app.config import Settings
    monkeypatch.setattr(store, "settings", Settings(**{**store.settings.__dict__, "watch_max": 1}))
    body = {"name": "a", "kind": "url", "url": "https://a.de/"}
    assert client.post("/api/watches", json=body).status_code == 201
    assert client.post("/api/watches", json=body).status_code == 409


def test_api_csrf_on_new_endpoints(client):
    h = {"Origin": "https://evil.example"}
    assert client.post("/api/watches", json={"name": "a", "kind": "url", "url": "https://a.de/"},
                       headers=h).status_code == 403
    assert client.post("/api/notify/test", json={"channel": "ntfy"}, headers=h).status_code == 403
    assert client.put("/api/notify/secret", json={"name": "ntfy_topic", "value": "x"}, headers=h).status_code == 403


@respx.mock
def test_api_notify_secrets_never_returned(client):
    respx.post(f"{API}/getMe").mock(return_value=httpx.Response(
        200, json={"ok": True, "result": {"username": "PriceScoutBot"}}))
    r = client.put("/api/notify/secret", json={"name": "telegram_bot_token", "value": TOKEN})
    assert r.status_code == 200 and r.json()["telegram_bot_token_set"] is True
    assert r.json()["telegram_bot_username"] == "PriceScoutBot"
    for path in ("/api/notify", "/api/settings", "/api/watches", "/api/notify/log"):
        assert TOKEN not in client.get(path).text
    assert client.put("/api/notify/secret", json={"name": "telegram_bot_token", "value": "123:abc/../x"}
                      ).status_code == 400
    assert client.put("/api/notify/secret", json={"name": "discord_webhook",
                                                  "value": "https://evil.tld/api/webhooks/1/a"}).status_code == 400
    assert client.put("/api/notify/secret", json={"name": "openrouter_api_key", "value": "x"}).status_code == 422
    r = client.post("/api/notify/telegram/link")
    assert r.status_code == 200 and r.json()["url"].startswith("https://t.me/PriceScoutBot?start=")
    assert client.get("/api/notify").json()["telegram_link_pending"] is True


def test_api_notify_settings_validation(client):
    assert client.put("/api/notify", json={"ntfy_url": "https://u:p@ntfy.lan"}).status_code == 400
    assert client.put("/api/notify", json={"quiet_start": "25:00"}).status_code == 422
    r = client.put("/api/notify", json={"ntfy_url": "https://ntfy.example/", "quiet_enabled": True})
    assert r.json()["ntfy_url"] == "https://ntfy.example" and r.json()["quiet_enabled"] is True


async def test_wipe_removes_alert_data():
    w = await store.create("X", "url", "https://a.de/", {}, {}, 60)
    await db.set_secret("telegram_chat_id", "1")
    await db.run("INSERT INTO watch_history(watch_id, ts, price) VALUES(?, 1, 1.0)", (w["id"],))
    await _queue(wid=w["id"])
    await db.wipe_all()
    for table in ("watches", "watch_history", "outbox", "leases", "settings"):
        assert (await db.run(f"SELECT COUNT(*) FROM {table}"))[0][0] == 0
