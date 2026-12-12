"""Lokale Persistenz (SQLite, WAL) für Einstellungen, Cache und optionalen Verlauf.

Datenschutz: Es werden keine IP-Adressen, User-Agents oder sonstige
personenbezogenen Daten gespeichert. Der Verlauf ist standardmäßig AUS
(Privacy by Default, Art. 25 DSGVO) und wird nach Ablauf automatisch gelöscht.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import orjson
from cryptography.fernet import Fernet, InvalidToken

from .config import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value BLOB NOT NULL, expires INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS cache_expires ON cache(expires);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    mode TEXT NOT NULL,
    label TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_ts ON history(ts);
"""

DEFAULT_SETTINGS: dict[str, Any] = {
    "history_enabled": False,
    "history_retention_days": 30,
    "llm_enabled": False,
    "openrouter_model": "google/gemini-2.5-flash-lite",
    "max_results": None,          # None -> ENV-Standard
    "use_browser": True,
    "exclude_domains": "",
    "portal_geizhals": True,      # Preisportale direkt auswerten
    "portal_idealo": True,
}

SECRET_KEYS = {"openrouter_api_key"}
# Umbenannte Einstellungen: alte Werte bestehender Installationen weiter übernehmen
LEGACY_KEYS = {"use_firecrawl": "use_browser"}


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._fernet: Fernet | None = None

    # ------------------------------------------------------------------ setup
    def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        self._conn = conn
        self._fernet = Fernet(self._derive_key())
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def _derive_key(self) -> bytes:
        secret = settings.app_secret
        if not secret:
            f = self.path.parent / ".secret"
            if f.exists():
                secret = f.read_text().strip()
            else:
                secret = secrets.token_urlsafe(48)
                # Datei direkt mit 0600 anlegen (kein Zeitfenster mit lesbaren Rechten)
                fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(secret)
        return base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())

    def _exec(self, sql: str, params: tuple = ()) -> list[tuple]:
        assert self._conn is not None, "Datenbank nicht geöffnet"
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    async def run(self, sql: str, params: tuple = ()) -> list[tuple]:
        return await asyncio.to_thread(self._exec, sql, params)

    # --------------------------------------------------------------- settings
    def get_settings_sync(self) -> dict[str, Any]:
        out = dict(DEFAULT_SETTINGS)
        stored: dict[str, Any] = {}
        legacy: dict[str, Any] = {}
        for key, value in self._exec("SELECT key, value FROM settings"):
            if key in SECRET_KEYS:
                continue
            try:
                parsed = orjson.loads(value)
            except orjson.JSONDecodeError:
                continue
            if key in LEGACY_KEYS:
                legacy[LEGACY_KEYS[key]] = parsed
            else:
                stored[key] = parsed
        out.update(legacy)
        out.update(stored)   # neue Schlüssel haben Vorrang vor umbenannten
        out["openrouter_api_key_set"] = bool(self.get_secret_sync("openrouter_api_key"))
        return out

    async def get_settings(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_settings_sync)

    async def update_settings(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            if key not in DEFAULT_SETTINGS:
                continue
            await self.run(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, orjson.dumps(value).decode()),
            )

    def get_secret_sync(self, key: str) -> str:
        rows = self._exec("SELECT value FROM settings WHERE key=?", (key,))
        if not rows:
            return ""
        assert self._fernet is not None
        try:
            return self._fernet.decrypt(rows[0][0].encode()).decode()
        except (InvalidToken, ValueError):
            return ""

    async def get_secret(self, key: str) -> str:
        return await asyncio.to_thread(self.get_secret_sync, key)

    async def set_secret(self, key: str, value: str) -> None:
        if key not in SECRET_KEYS:
            raise ValueError("unbekannter Schlüssel")
        if not value:
            await self.run("DELETE FROM settings WHERE key=?", (key,))
            return
        assert self._fernet is not None
        token = self._fernet.encrypt(value.encode()).decode()
        await self.run(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, token),
        )

    # ------------------------------------------------------------------ cache
    @staticmethod
    def cache_key(*parts: str) -> str:
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()

    async def cache_get(self, key: str) -> Any | None:
        rows = await self.run("SELECT value, expires FROM cache WHERE key=?", (key,))
        if not rows:
            return None
        value, expires = rows[0]
        if expires < int(time.time()):
            return None
        return orjson.loads(value)

    async def cache_set(self, key: str, value: Any, ttl: int) -> None:
        if ttl <= 0:
            return
        await self.run(
            "INSERT INTO cache(key, value, expires) VALUES(?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, expires=excluded.expires",
            (key, orjson.dumps(value), int(time.time()) + ttl),
        )

    async def cache_clear(self) -> int:
        rows = await self.run("SELECT COUNT(*) FROM cache")
        await self.run("DELETE FROM cache")
        return rows[0][0]

    # ---------------------------------------------------------------- history
    async def history_add(self, mode: str, label: str, summary: dict) -> None:
        await self.run(
            "INSERT INTO history(ts, mode, label, summary) VALUES(?, ?, ?, ?)",
            (int(time.time()), mode, label[:300], orjson.dumps(summary).decode()),
        )

    async def history_list(self, limit: int = 50) -> list[dict]:
        rows = await self.run(
            "SELECT id, ts, mode, label, summary FROM history ORDER BY ts DESC LIMIT ?", (limit,)
        )
        return [
            {"id": r[0], "ts": r[1], "mode": r[2], "label": r[3], "summary": orjson.loads(r[4])}
            for r in rows
        ]

    async def history_delete(self, item_id: int | None = None) -> None:
        if item_id is None:
            await self.run("DELETE FROM history")
        else:
            await self.run("DELETE FROM history WHERE id=?", (item_id,))

    # ---------------------------------------------------------------- upkeep
    async def housekeeping(self) -> None:
        """Abgelaufene Cache-Einträge und Verlauf gemäß Aufbewahrungsfrist löschen."""
        now = int(time.time())
        await self.run("DELETE FROM cache WHERE expires < ?", (now,))
        s = await self.get_settings()
        days = int(s.get("history_retention_days") or 30)
        await self.run("DELETE FROM history WHERE ts < ?", (now - days * 86400,))

    async def wipe_all(self) -> None:
        """Löscht alle gespeicherten Daten (Recht auf Löschung, Art. 17 DSGVO)."""
        await self.run("DELETE FROM cache")
        await self.run("DELETE FROM history")
        await self.run("DELETE FROM settings")
        await self.run("VACUUM")


db = Database(settings.data_dir / "pricescout.db")
