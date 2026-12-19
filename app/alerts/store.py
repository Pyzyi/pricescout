"""Datenzugriff für Preisalarme, Preisverlauf, Outbox und Leases.

Alle zusammengehörigen Änderungen laufen über ``db.transaction`` (atomar). Ergebnisse einer
Prüfung werden nur geschrieben, solange der eigene Lease noch gilt (``lease_owner``) – so
überschreibt ein abgelaufener oder gelöschter Alarm nichts und eine Löschung (Art. 17 DSGVO)
kann nicht durch eine gerade laufende Prüfung „wiederbelebt“ werden.
"""
from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

import orjson

from ..config import settings
from ..db import db
from .messages import Message

OWNER = secrets.token_hex(8)          # Kennung dieses Prozesses (mehrere uvicorn-Worker)
INTERVALS = (15, 30, 60, 120, 180, 360, 720, 1440)
HISTORY_MAX_PER_WATCH = 2000

_COLS = "id, created, name, kind, url, identity, rules, interval_min, enabled, next_check, lease_until, state"


class LimitError(Exception):
    pass


def min_interval(kind: str) -> int:
    return settings.watch_min_interval_product if kind == "product" else settings.watch_min_interval


def effective_interval(kind: str, interval: int) -> int:
    """Untergrenze serverseitig erzwingen – auch für ältere/manuell geänderte Einträge."""
    return max(int(interval or 60), min_interval(kind), 5)


def _row(r: tuple, now: int | None = None) -> dict[str, Any]:
    now = now or int(time.time())
    return {
        "id": r[0], "created": r[1], "name": r[2], "kind": r[3], "url": r[4],
        "identity": orjson.loads(r[5]), "rules": orjson.loads(r[6]),
        "interval_min": effective_interval(r[3], r[7]), "enabled": bool(r[8]), "next_check": r[9],
        "running": r[10] > now, "state": orjson.loads(r[11]),
    }


async def create(name: str, kind: str, url: str, identity: dict, rules: dict, interval: int,
                 enabled: bool = True) -> dict[str, Any]:
    now = int(time.time())

    def tx(conn: sqlite3.Connection) -> int:
        (count,) = conn.execute("SELECT COUNT(*) FROM watches").fetchone()
        if count >= settings.watch_max:
            raise LimitError(f"Höchstens {settings.watch_max} Alarme möglich.")
        cur = conn.execute(
            "INSERT INTO watches(created, name, kind, url, identity, rules, interval_min, enabled, next_check) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now, name, kind, url, orjson.dumps(identity).decode(), orjson.dumps(rules).decode(),
             effective_interval(kind, interval), int(enabled), now),   # erste Prüfung sofort
        )
        return int(cur.lastrowid or 0)

    wid = await db.transaction(tx)
    w = await get(wid)
    assert w is not None
    return w


async def get(wid: int) -> dict[str, Any] | None:
    rows = await db.run(f"SELECT {_COLS} FROM watches WHERE id=?", (wid,))  # noqa: S608
    return _row(rows[0]) if rows else None


async def list_all() -> list[dict[str, Any]]:
    now = int(time.time())
    rows = await db.run(f"SELECT {_COLS} FROM watches ORDER BY created DESC")  # noqa: S608
    return [_row(r, now) for r in rows]


async def update(wid: int, fields: dict[str, Any]) -> dict[str, Any] | None:
    w = await get(wid)
    if w is None:
        return None
    sets: list[str] = []
    params: list[Any] = []
    if "name" in fields:
        sets.append("name=?")
        params.append(fields["name"])
    if "rules" in fields:
        rules = {**w["rules"], **fields["rules"]}
        sets.append("rules=?")
        params.append(orjson.dumps(rules).decode())
    if "interval_min" in fields:
        sets.append("interval_min=?")
        params.append(effective_interval(w["kind"], fields["interval_min"]))
    if "enabled" in fields:
        sets.append("enabled=?")
        params.append(int(bool(fields["enabled"])))
        if fields["enabled"] and not w["enabled"]:
            sets.append("next_check=?")   # sofort prüfen, aber höchstens einmal pro Minute
            params.append(max(int(time.time()), int(w["state"].get("last_check") or 0) + 60))
    if sets:
        await db.run(f"UPDATE watches SET {', '.join(sets)} WHERE id=?", (*params, wid))  # noqa: S608
    return await get(wid)


async def delete(wid: int) -> bool:
    def tx(conn: sqlite3.Connection) -> int:
        return conn.execute("DELETE FROM watches WHERE id=?", (wid,)).rowcount
    return bool(await db.transaction(tx))


async def request_check(wid: int, cooldown: int = 60) -> str:
    """Alarm zur sofortigen Prüfung vormerken. Rückgabe: ok | missing | disabled | busy | cooldown"""
    now = int(time.time())
    w = await get(wid)
    if w is None:
        return "missing"
    if not w["enabled"]:
        return "disabled"
    if w["running"]:
        return "busy"
    if now - int(w["state"].get("last_check") or 0) < cooldown:
        return "cooldown"
    await db.run("UPDATE watches SET next_check=? WHERE id=? AND lease_until<?", (now, wid, now))
    return "ok"


async def history(wid: int, days: int = 90, limit: int = 500) -> list[dict[str, Any]]:
    since = int(time.time()) - days * 86400
    rows = await db.run(
        "SELECT ts, price, avail FROM (SELECT rowid AS r, ts, price, avail FROM watch_history WHERE watch_id=? "
        "AND ts>=? ORDER BY ts DESC, rowid DESC LIMIT ?) ORDER BY ts, r", (wid, since, limit))
    return [{"ts": r[0], "price": r[1], "avail": r[2]} for r in rows]


async def sparklines(points: int = 40) -> dict[int, list[float]]:
    """Letzte Preise je Alarm für die Übersicht (eine Abfrage statt N)."""
    rows = await db.run(
        "SELECT watch_id, price FROM (SELECT watch_id, price, ts, ROW_NUMBER() OVER "
        "(PARTITION BY watch_id ORDER BY ts DESC, rowid DESC) AS rn, rowid AS r FROM watch_history "
        "WHERE price IS NOT NULL) WHERE rn<=? ORDER BY watch_id, ts, r", (points,))
    out: dict[int, list[float]] = {}
    for wid, price in rows:
        out.setdefault(wid, []).append(price)
    return out


# ------------------------------------------------------------------ Scheduler
async def claim_due(now: int, limit: int, lease_secs: int, exclude: set[int] | frozenset = frozenset()
                    ) -> list[dict[str, Any]]:
    """Fällige Alarme atomar reservieren. Jede Reservierung erhält einen eigenen Lease-Token:
    eine abgelaufene, aber noch laufende Prüfung kann so nichts mehr überschreiben."""
    if limit <= 0:
        return []
    lease = f"{OWNER}:{secrets.token_hex(6)}"
    skip = sorted(exclude)
    not_in = f" AND id NOT IN ({','.join('?' * len(skip))})" if skip else ""

    def tx(conn: sqlite3.Connection) -> list[tuple]:
        ids = [r[0] for r in conn.execute(
            "UPDATE watches SET lease_owner=?, lease_until=? WHERE id IN (SELECT id FROM watches "  # noqa: S608
            f"WHERE enabled=1 AND next_check<=? AND lease_until<?{not_in} ORDER BY next_check LIMIT ?) RETURNING id",
            (lease, now + lease_secs, now, now, *skip, limit)).fetchall()]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return conn.execute(f"SELECT {_COLS} FROM watches WHERE id IN ({marks})", ids).fetchall()  # noqa: S608

    rows = [_row(r, 1) for r in await db.transaction(tx)]
    for w in rows:
        w["lease"] = lease
    return rows


async def finish(wid: int, lease: str, state: dict[str, Any], next_check: int,
                 point: tuple[float | None, str] | None, messages: list[tuple[str, Message]]) -> bool:
    """Prüfergebnis, Verlaufspunkt und Benachrichtigungen in EINER Transaktion speichern."""
    now = int(time.time())

    def tx(conn: sqlite3.Connection) -> bool:
        cur = conn.execute(
            "UPDATE watches SET state=?, next_check=?, lease_owner='', lease_until=0 "
            "WHERE id=? AND lease_owner=?", (orjson.dumps(state).decode(), next_check, wid, lease))
        if cur.rowcount == 0:
            return False   # gelöscht oder Lease verloren – nichts schreiben
        if point is not None:
            conn.execute("INSERT INTO watch_history(watch_id, ts, price, avail) VALUES(?, ?, ?, ?)",
                         (wid, now, point[0], point[1]))
            conn.execute(
                "DELETE FROM watch_history WHERE watch_id=? AND ts < (SELECT ts FROM watch_history "
                "WHERE watch_id=? ORDER BY ts DESC LIMIT 1 OFFSET ?)", (wid, wid, HISTORY_MAX_PER_WATCH - 1))
        for channel, msg in messages:
            enqueue_sync(conn, wid, channel, msg, now)
        return True

    return await db.transaction(tx)


async def release(wid: int, lease: str, next_check: int) -> None:
    await db.run("UPDATE watches SET lease_owner='', lease_until=0, next_check=? WHERE id=? AND lease_owner=?",
                 (next_check, wid, lease))


async def spread_overdue(now: int, window: int = 600) -> None:
    """Nach Ausfallzeiten überfällige Alarme verteilen statt alle gleichzeitig zu prüfen."""
    rows = await db.run("SELECT id FROM watches WHERE enabled=1 AND next_check < ?", (now - 60,))
    for (wid,) in rows:
        await db.run("UPDATE watches SET next_check=? WHERE id=?",
                     (now + secrets.randbelow(max(window, 1)), wid))


# ------------------------------------------------------------------ Outbox
def enqueue_sync(conn: sqlite3.Connection, wid: int | None, channel: str, msg: Message, now: int) -> None:
    conn.execute("INSERT INTO outbox(created, watch_id, channel, payload, next_attempt) VALUES(?, ?, ?, ?, ?)",
                 (now, wid, channel, orjson.dumps(msg.to_dict()).decode(), now))


SENDING_TIMEOUT = 120


async def outbox_due(now: int, limit: int = 20) -> list[dict[str, Any]]:
    """Fällige Nachrichten; „sending“ mit abgelaufener Frist = Absturz während des Versands."""
    rows = await db.run(
        "SELECT id, watch_id, channel, payload, attempts FROM outbox WHERE status IN ('pending', 'sending') "
        "AND next_attempt<=? ORDER BY id LIMIT ?", (now, limit))
    return [{"id": r[0], "watch_id": r[1], "channel": r[2], "payload": orjson.loads(r[3]), "attempts": r[4]}
            for r in rows]


async def outbox_claim(oid: int, now: int) -> int | None:
    """Eine Nachricht atomar zum Versand reservieren (kein Doppelversand bei mehreren Workern).
    Zählt den Versuch sofort – auch ein Absturz während des Versands verbraucht einen Versuch.
    Rückgabe: Anzahl Versuche inkl. diesem, oder None, wenn nicht (mehr) fällig."""
    rows = await db.run(
        "UPDATE outbox SET status='sending', attempts=attempts+1, next_attempt=? WHERE id=? "
        "AND status IN ('pending', 'sending') AND next_attempt<=? RETURNING attempts",
        (int(time.time()) + SENDING_TIMEOUT, oid, now))
    return int(rows[0][0]) if rows else None


async def outbox_mark(oid: int, status: str, *, attempts: int | None = None, next_attempt: int | None = None,
                      error: str = "") -> None:
    now = int(time.time())
    await db.run(
        "UPDATE outbox SET status=?, attempts=COALESCE(?, attempts), next_attempt=COALESCE(?, next_attempt), "
        "sent_ts=CASE WHEN ?='sent' THEN ? ELSE sent_ts END, last_error=? WHERE id=?",
        (status, attempts, next_attempt, status, now, error[:200], oid))


async def outbox_log(limit: int = 50) -> list[dict[str, Any]]:
    rows = await db.run(
        "SELECT id, created, channel, payload, status, attempts, sent_ts, last_error FROM outbox "
        "ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        p = orjson.loads(r[3])
        out.append({"id": r[0], "created": r[1], "channel": r[2], "title": p.get("title", ""),
                    "status": r[4], "attempts": r[5], "sent_ts": r[6], "error": r[7]})
    return out


# ------------------------------------------------------------------ Leases
async def acquire_lease(name: str, ttl: int) -> bool:
    """Nur ein Prozess je Aufgabe (Scheduler, Versand, Telegram) – wichtig bei WORKERS > 1."""
    now = int(time.time())

    def tx(conn: sqlite3.Connection) -> bool:
        conn.execute(
            "INSERT INTO leases(name, owner, until) VALUES(?, ?, ?) ON CONFLICT(name) DO UPDATE SET "
            "owner=excluded.owner, until=excluded.until WHERE leases.owner=excluded.owner OR leases.until<?",
            (name, OWNER, now + ttl, now))
        row = conn.execute("SELECT owner FROM leases WHERE name=?", (name,)).fetchone()
        return bool(row and row[0] == OWNER)

    return await db.transaction(tx)


async def drop_leases() -> None:
    await db.run("DELETE FROM leases WHERE owner=?", (OWNER,))
    await db.run("UPDATE watches SET lease_owner='', lease_until=0 WHERE lease_owner LIKE ?", (OWNER + ":%",))
