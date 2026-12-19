"""Hintergrund-Dienste der Preisalarme: Prüf-Scheduler, Outbox-Versand, Telegram-Bot.

* Fällige Alarme werden per atomarem Lease reserviert (sicher auch bei WORKERS > 1).
* Je Alarm ein eigenes Intervall (serverseitige Untergrenze), ±10 % Jitter gegen Lastspitzen,
  gestaffelte Wiederholung bei Fehlern (5 min → 15 min → 60 min → Intervall, max. 24 h).
* Benachrichtigungen werden in derselben Transaktion wie der neue Zustand gespeichert und
  anschließend von der Outbox zuverlässig zugestellt.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from typing import Any

from ..config import settings
from ..db import db
from . import store, telegram
from .channels import enabled_channels
from .messages import Message
from .observe import PRODUCT_TIMEOUT, ObserveError, observe
from .outbox import deliver_due
from .rules import Event, Rules, evaluate, money

log = logging.getLogger("pricescout.alerts")

TICK = 20
LEASE_SECS = PRODUCT_TIMEOUT + 120
FAIL_STEPS = (300, 900, 3600)
MAX_DELAY = 86400

check_wake = asyncio.Event()
outbox_wake = asyncio.Event()
_running: dict[int, asyncio.Task] = {}
_tasks: list[asyncio.Task] = []

TITLES = {"target": "Zielpreis erreicht", "target_again": "Noch günstiger", "stock": "Wieder lieferbar",
          "drop": "Preis gesunken", "low": "Neuer Tiefstpreis", "error": "Alarm gestört",
          "recovered": "Alarm läuft wieder"}
ORDER = ("target", "target_again", "stock", "drop", "low", "error", "recovered")


def next_delay(interval_min: int, fail_count: int, ok: bool, recheck: bool, kind: str = "url") -> int:
    interval = interval_min * 60
    if recheck:
        delay = 300
    elif ok:
        delay = interval
    elif fail_count <= len(FAIL_STEPS):
        delay = min(FAIL_STEPS[max(fail_count, 1) - 1], interval)
    else:
        delay = max(interval, min(interval * 2 ** (fail_count - len(FAIL_STEPS)), MAX_DELAY))
    if kind == "product":   # Komplettsuche über alle Shops: auch Wiederholungen nicht zu oft
        delay = max(delay, min(interval, max(900, settings.watch_min_interval_product * 15)))
    return max(60, int(delay * random.uniform(0.9, 1.1)))


def compose(watch: dict[str, Any], events: list[Event], state: dict[str, Any]) -> Message:
    kinds = sorted({e.kind for e in events}, key=ORDER.index)
    title = f"{TITLES[kinds[0]]}: {watch['name']}"
    lines = [e.text for e in sorted(events, key=lambda e: ORDER.index(e.kind))]
    if state.get("price") is not None and kinds[0] not in ("error",):
        shop = f" bei {state['shop']}" if state.get("shop") else ""
        lines.append(f"Aktuell {money(state['price'], state.get('currency', 'EUR'))}{shop}")
    url = state.get("offer_url") or watch.get("url") or ""
    prio = "high" if kinds[0] in ("target", "target_again", "stock") else "default"
    return Message(title=title, lines=lines, url=url, priority=prio)


async def check_one(watch: dict[str, Any]) -> None:
    wid = watch["id"]
    error: str | None = None
    obs = None
    try:
        obs = await observe(watch)
    except ObserveError as exc:
        error = str(exc)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await asyncio.shield(store.release(wid, watch["lease"], int(time.time()) + 300))
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("Alarm-Prüfung fehlgeschlagen: %s", type(exc).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
        error = "Interner Fehler"
    now = int(time.time())
    s = await db.get_settings()
    res = evaluate(Rules.from_dict(watch["rules"]), watch["state"], obs, error, now, settings.currency)
    events = [e for e in res.events if e.kind not in ("error", "recovered") or s.get("notify_errors", True)]
    messages: list[tuple[str, Message]] = []
    if events:
        msg = compose(watch, events, res.state)
        messages = [(c, msg) for c in enabled_channels(s)]
    point = (res.state.get("price"), res.state.get("avail", "")) if res.ok and not res.recheck else None
    delay = next_delay(watch["interval_min"], int(res.state.get("fail_count") or 0), res.ok, res.recheck,
                       watch["kind"])
    if await store.finish(wid, watch["lease"], res.state, now + delay, point, messages) and messages:
        outbox_wake.set()


async def _run_check(watch: dict[str, Any]) -> None:
    try:
        await check_one(watch)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.error("Alarm-Prüfung abgebrochen: %s", type(exc).__name__)
        with contextlib.suppress(Exception):
            await store.release(watch["id"], watch["lease"], int(time.time()) + 900)
    finally:
        _running.pop(watch["id"], None)


async def _wait(event: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await event.wait()
    event.clear()


async def scheduler_loop() -> None:
    with contextlib.suppress(Exception):
        await store.spread_overdue(int(time.time()))
    while True:
        try:
            free = settings.watch_concurrency - len(_running)
            if free > 0 and await store.acquire_lease("scheduler", TICK * 4):
                for w in await store.claim_due(int(time.time()), free, LEASE_SECS, set(_running)):
                    _running[w["id"]] = asyncio.create_task(_run_check(w))
        except Exception as exc:  # noqa: BLE001 – der Scheduler darf nie stehen bleiben
            log.error("Scheduler-Fehler: %s", type(exc).__name__)
        await _wait(check_wake, TICK)


async def outbox_loop() -> None:
    while True:
        try:
            if await store.acquire_lease("outbox", 120):
                await deliver_due()
        except Exception as exc:  # noqa: BLE001
            log.error("Versand-Fehler: %s", type(exc).__name__)
        await _wait(outbox_wake, 15)


def start() -> None:
    global check_wake, outbox_wake
    check_wake, outbox_wake = asyncio.Event(), asyncio.Event()   # an die laufende Schleife binden
    if not settings.watch_enabled:
        log.info("Preisalarme deaktiviert (WATCH_ENABLED=false)")
        return
    _tasks.extend([asyncio.create_task(scheduler_loop()), asyncio.create_task(outbox_loop()),
                   asyncio.create_task(telegram.poll_loop())])


async def stop() -> None:
    tasks = _tasks + list(_running.values())
    for t in tasks:
        t.cancel()
    for t in tasks:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await t
    _tasks.clear()
    _running.clear()
    with contextlib.suppress(Exception):
        await store.drop_leases()


def status() -> dict[str, Any]:
    return {"enabled": settings.watch_enabled, "running": sorted(_running), "concurrency": settings.watch_concurrency,
            "min_interval": settings.watch_min_interval, "min_interval_product": settings.watch_min_interval_product,
            "max_watches": settings.watch_max, "intervals": store.INTERVALS, "telegram": telegram.state()}
