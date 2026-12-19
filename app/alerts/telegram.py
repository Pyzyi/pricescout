"""Telegram-Bot: Verknüpfung per Einmal-Code und optionale Befehle (/liste, /status, /hilfe).

Verknüpfung: Die Oberfläche erzeugt einen zufälligen Code (10 min gültig, nur als Hash
gespeichert) und zeigt den Link ``t.me/<bot>?start=<code>``. Der erste *private* Chat, der
``/start <code>`` sendet, wird verknüpft; der Code ist danach verbraucht. Nachrichten anderer
Chats werden stillschweigend ignoriert (kein Spam-Verstärker).
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import secrets
import time
from typing import Any

import orjson

from ..db import db
from . import store
from .channels import BOT_NAME_RE, NotifyError, telegram_call
from .rules import money

log = logging.getLogger("pricescout.alerts")

LINK_TTL = 600
POLL_TIMEOUT = 25
REPLY_GAP = 1.5
wake = asyncio.Event()
_state: dict[str, Any] = {"status": "idle"}
_last_reply = 0.0


def state() -> dict[str, Any]:
    return dict(_state)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def get_link() -> dict[str, Any] | None:
    raw = await db.get_secret("telegram_link")
    if not raw:
        return None
    try:
        link = orjson.loads(raw)
    except orjson.JSONDecodeError:
        return None
    return link if isinstance(link, dict) and int(link.get("exp", 0)) > time.time() else None


async def create_link(username: str) -> tuple[str, int]:
    if not BOT_NAME_RE.fullmatch(username or ""):
        raise NotifyError("Telegram: Bot-Name unbekannt – Token erneut speichern", permanent=True)
    code = secrets.token_urlsafe(16)
    now = int(time.time())
    await db.set_secret("telegram_link", orjson.dumps({"hash": _hash(code), "exp": now + LINK_TTL,
                                                       "created": now}).decode())
    wake.set()
    return f"https://t.me/{username}?start={code}", now + LINK_TTL


async def unlink() -> None:
    await db.set_secret("telegram_chat_id", "")
    await db.set_secret("telegram_link", "")


async def bot_info(token: str) -> str:
    """Prüft den Token (getMe) und liefert den Bot-Benutzernamen."""
    me = await telegram_call(token, "getMe", {})
    username = str((me or {}).get("username") or "")
    if not BOT_NAME_RE.fullmatch(username):
        raise NotifyError("Telegram: unerwartete Antwort", permanent=True)
    return username


async def _reply(token: str, chat_id: int, text: str) -> None:
    global _last_reply
    gap = REPLY_GAP - (time.monotonic() - _last_reply)
    if gap > 0:
        await asyncio.sleep(gap)
    _last_reply = time.monotonic()
    with contextlib.suppress(NotifyError):
        await telegram_call(token, "sendMessage", {"chat_id": chat_id, "text": text[:4000],
                                                   "link_preview_options": {"is_disabled": True}})


async def _command(token: str, chat_id: int, text: str) -> None:
    cmd = text.split()[0].split("@")[0].lower() if text.split() else ""
    if cmd in ("/liste", "/list"):
        watches = await store.list_all()
        if not watches:
            await _reply(token, chat_id, "Keine Preisalarme angelegt.")
            return
        lines = []
        for w in watches[:30]:
            st = w["state"]
            price = money(st.get("price"), st.get("currency", "EUR")) if st.get("price") else "–"
            flag = "" if w["enabled"] else " (pausiert)"
            if st.get("known_avail") == "out_of_stock":
                flag += " · ausverkauft"
            lines.append(f"• {w['name'][:80]}: {price}{flag}")
        await _reply(token, chat_id, "Preisalarme:\n" + "\n".join(lines))
    elif cmd == "/status":
        watches = await store.list_all()
        active = sum(1 for w in watches if w["enabled"])
        broken = sum(1 for w in watches if int(w["state"].get("fail_count") or 0) >= 3)
        await _reply(token, chat_id, f"PriceScout läuft. {active} aktive Alarme, {broken} mit Fehlern.")
    elif cmd in ("/hilfe", "/help", "/start"):
        await _reply(token, chat_id, "PriceScout-Befehle:\n/liste – alle Preisalarme\n/status – Zustand\n"
                                     "/hilfe – diese Hilfe\nAlarme werden in der PriceScout-Oberfläche angelegt.")


async def handle_update(token: str, upd: dict[str, Any], commands: bool) -> None:
    msg = upd.get("message")
    if not isinstance(msg, dict):
        return
    chat = msg.get("chat") or {}
    text = str(msg.get("text") or "")[:300].strip()
    chat_id = chat.get("id")
    if not isinstance(chat_id, int) or not text.startswith("/"):
        return
    linked = await db.get_secret("telegram_chat_id")
    if text.startswith("/start ") and chat.get("type") == "private":
        link = await get_link()
        code = text[7:].strip()
        if link and 8 <= len(code) <= 64 and int(msg.get("date") or 0) >= int(link.get("created", 0)) - 5 \
                and hmac.compare_digest(_hash(code), str(link.get("hash", ""))):
            await db.set_secret("telegram_chat_id", str(chat_id))
            await db.set_secret("telegram_link", "")
            log.info("Telegram-Chat verknüpft")
            await _reply(token, chat_id, "✅ PriceScout ist verknüpft. Preisalarme kommen ab jetzt hierher.\n"
                                         "/hilfe zeigt die Befehle.")
            return
    if linked and str(chat_id) == linked and commands:
        await _command(token, chat_id, text)


async def _skip_backlog(token: str) -> int:
    """Beim Start alte Nachrichten überspringen (nicht erneut beantworten)."""
    res = await telegram_call(token, "getUpdates", {"offset": -1, "limit": 1, "timeout": 0})
    return int(res[-1]["update_id"]) + 1 if res else 0


async def _wait(seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await wake.wait()
    wake.clear()


async def poll_loop() -> None:
    global wake
    wake = asyncio.Event()
    offset: int | None = None
    token_seen = ""
    while True:
        try:
            token = await db.get_secret("telegram_bot_token")
            s = await db.get_settings()
            linked = bool(await db.get_secret("telegram_chat_id"))
            pending = await get_link() is not None
            needed = token and s.get("notify_telegram") and (pending or (linked and s.get("telegram_commands")))
            if not needed or not await store.acquire_lease("telegram", POLL_TIMEOUT * 3):
                _state.update(status="idle" if not token else _state.get("status", "idle"))
                await _wait(30)
                continue
            if token != token_seen:
                token_seen = token
                stored = await db.get_internal("telegram_offset")
                # Offset gehört zum Token (Hash), damit ein neuer Bot nicht mit fremdem Offset startet
                same_bot = isinstance(stored, dict) and stored.get("bot") == _hash(token)
                offset = stored.get("offset") if same_bot else None
            if offset is None:
                offset = await _skip_backlog(token) if not pending else 0
            res = await telegram_call(token, "getUpdates", {
                "offset": offset, "timeout": POLL_TIMEOUT, "allowed_updates": ["message"]},
                timeout_s=POLL_TIMEOUT + 10)
            _state.update(status="ok", error="")
            for upd in res or []:
                if isinstance(upd, dict) and isinstance(upd.get("update_id"), int):
                    offset = max(offset or 0, upd["update_id"] + 1)
                    await db.set_internal("telegram_offset", {"bot": _hash(token), "offset": offset})
                    await handle_update(token, upd, bool(s.get("telegram_commands")))
        except asyncio.CancelledError:
            raise
        except NotifyError as exc:
            _state.update(status="error", error=exc.message)
            await _wait(300 if exc.permanent else 60 if exc.conflict else 15)
        except Exception as exc:  # noqa: BLE001
            log.error("Telegram-Abfrage fehlgeschlagen: %s", type(exc).__name__)
            _state.update(status="error", error="Interner Fehler")
            await _wait(30)
