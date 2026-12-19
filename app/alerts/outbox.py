"""Zuverlässiger Versand: Nachrichten liegen persistent in der Outbox und werden mit
Wiederholungen (Backoff, Telegram/Discord ``retry_after``) zugestellt. Ruhezeiten verschieben
den Versand, statt Nachrichten zu verwerfen."""
from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import settings
from ..db import db
from . import store
from .channels import LABELS, NotifyError, send
from .messages import Message

log = logging.getLogger("pricescout.alerts")

BACKOFF = (30, 120, 600, 1800, 3600, 7200, 10800, 21600, 21600, 43200, 43200)
MAX_ATTEMPTS = len(BACKOFF) + 1     # ≈ 2 Tage Zustellversuche


def _tz() -> dt.tzinfo:
    try:
        return ZoneInfo(settings.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return dt.UTC


def _hm(value: str) -> dt.time | None:
    try:
        h, m = (int(x) for x in str(value).split(":", 1))
        return dt.time(h, m)
    except (ValueError, TypeError):
        return None


def quiet_until(s: dict[str, Any], now: float) -> int | None:
    """Ende der Ruhezeit als Unix-Zeit, falls `now` in der Ruhezeit liegt."""
    if not s.get("quiet_enabled"):
        return None
    start, end = _hm(s.get("quiet_start", "")), _hm(s.get("quiet_end", ""))
    if start is None or end is None or start == end:
        return None
    local = dt.datetime.fromtimestamp(now, _tz())
    t = local.time().replace(second=0, microsecond=0)
    inside = (start <= t < end) if start < end else (t >= start or t < end)
    if not inside:
        return None
    end_dt = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if end_dt <= local:
        end_dt += dt.timedelta(days=1)
    return int(end_dt.timestamp())


async def deliver_due(now: int | None = None) -> int:
    """Fällige Nachrichten zustellen. Rückgabe: Anzahl erfolgreich gesendeter Nachrichten."""
    now = now or int(time.time())
    rows = await store.outbox_due(now)
    if not rows:
        return 0
    s = await db.get_settings()
    quiet = quiet_until(s, now)
    blocked: set[str] = set()
    sent = 0
    for row in rows:
        oid, channel = row["id"], row["channel"]
        msg = Message.from_dict(row["payload"])
        if channel in blocked:
            continue
        if not s.get(f"notify_{channel}"):
            await store.outbox_mark(oid, "failed", error="Kanal deaktiviert")
            continue
        if quiet and not msg.test:
            await store.outbox_mark(oid, "pending", next_attempt=quiet)
            continue
        if not await store.acquire_lease("outbox", 120):   # Lease verlängern; sonst anderer Worker zuständig
            break
        attempts = await store.outbox_claim(oid, now)
        if attempts is None:   # gelöscht oder von anderem Worker übernommen
            continue
        try:
            await send(channel, msg, s)
        except NotifyError as exc:
            if exc.retry_after is not None and attempts < MAX_ATTEMPTS:
                blocked.add(channel)
                await store.outbox_mark(oid, "pending", attempts=attempts,
                                        next_attempt=now + int(exc.retry_after) + 1, error=exc.message)
            elif exc.permanent or attempts >= MAX_ATTEMPTS:
                await store.outbox_mark(oid, "failed", attempts=attempts, error=exc.message)
                log.warning("Benachrichtigung über %s endgültig fehlgeschlagen", LABELS.get(channel, channel))
            else:
                delay = BACKOFF[min(attempts - 1, len(BACKOFF) - 1)]
                await store.outbox_mark(oid, "pending", attempts=attempts, next_attempt=now + delay,
                                        error=exc.message)
            continue
        except Exception as exc:  # noqa: BLE001 – Versand darf die Schleife nie beenden
            log.error("Versandfehler: %s", type(exc).__name__)
            await store.outbox_mark(oid, "pending", attempts=attempts, next_attempt=now + BACKOFF[0],
                                    error="Interner Fehler")
            continue
        await store.outbox_mark(oid, "sent", attempts=attempts, error="")
        sent += 1
    return sent
