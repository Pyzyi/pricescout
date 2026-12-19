"""Benachrichtigungskanäle: Telegram, ntfy, Gotify, Discord.

Sicherheit:
* Zugangsdaten (Bot-Token, Topic, Tokens, Webhook) liegen verschlüsselt in der DB und werden
  erst beim Versand gelesen; sie gelangen nie in Logs, Fehlermeldungen oder die Outbox.
* httpx-Ausnahmen enthalten die URL (bei Telegram inkl. Token) – deshalb werden sie stets durch
  feste Texte ersetzt (``raise … from None``) und nie per ``str(exc)`` weitergegeben.
* Shop-Daten in Nachrichten werden je Kanal escaped (Telegram-HTML) bzw. als reiner Text gesendet,
  Discord-Erwähnungen (@everyone) sind abgeschaltet.
"""
from __future__ import annotations

import html
import math
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import orjson

from ..db import db
from ..providers.http import ResponseTooLarge, get_client, get_public_client, read_capped
from .messages import Message

CHANNELS = ("telegram", "ntfy", "gotify", "discord")
LABELS = {"telegram": "Telegram", "ntfy": "ntfy", "gotify": "Gotify", "discord": "Discord"}
TELEGRAM_API = "https://api.telegram.org"
TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,64}$", re.ASCII)
BOT_NAME_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$", re.ASCII)
TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$", re.ASCII)
SIMPLE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-~+/=]{1,200}$", re.ASCII)
_DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
_DISCORD_PATH = re.compile(r"^/api/webhooks/\d{1,25}/[A-Za-z0-9_-]{1,100}$", re.ASCII)
HEADERS = {"User-Agent": "PriceScout", "Accept": "application/json"}
MAX_RESPONSE = 256 * 1024
MAX_RETRY_AFTER = 3600


class NotifyError(Exception):
    """Fehler beim Versand. `message` ist ein fester, unbedenklicher Text."""

    def __init__(self, message: str, *, permanent: bool = False, retry_after: float | None = None,
                 conflict: bool = False):
        super().__init__(message)
        self.message = message
        self.conflict = conflict
        self.permanent = permanent
        self.retry_after = retry_after


# ------------------------------------------------------------------ Validierung
def validate_base_url(url: str) -> str:
    """Server-URL für ntfy/Gotify (vom Betreiber gesetzt, darf im LAN liegen)."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if not (url.isascii() and url.isprintable()):
        raise ValueError("Ungültige Server-URL")
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise ValueError("Ungültige Server-URL") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or "\\" in url or len(url) > 2048
            or any(c.isspace() for c in url)):
        raise ValueError("Ungültige Server-URL (nur http(s) ohne Zugangsdaten)")
    return url


def validate_discord(url: str) -> str:
    url = (url or "").strip()
    if not (url.isascii() and url.isprintable()) or " " in url:
        raise ValueError("Ungültige Discord-Webhook-URL")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("Ungültige Discord-Webhook-URL") from None
    if (parts.scheme != "https" or (parts.hostname or "") not in _DISCORD_HOSTS or port is not None
            or parts.username or parts.password or parts.query or parts.fragment or "\\" in url
            or parts.netloc.lower() != parts.hostname or not _DISCORD_PATH.fullmatch(parts.path)):
        raise ValueError("Ungültige Discord-Webhook-URL (https://discord.com/api/webhooks/…)")
    return urlunsplit(parts)


# ------------------------------------------------------------------ HTTP
def _retry_after(r: httpx.Response, data: Any) -> float:
    value: Any = None
    if isinstance(data, dict):
        value = (data.get("parameters") or {}).get("retry_after") if "parameters" in data else data.get("retry_after")
    if value is None:
        value = r.headers.get("retry-after")
    try:
        f = float(value)
    except (TypeError, ValueError):
        f = 60.0
    return min(max(f, 1.0), MAX_RETRY_AFTER) if math.isfinite(f) else 60.0


async def _post(client: httpx.AsyncClient, url: str, label: str, json: Any,
                headers: dict[str, str] | None = None, timeout_s: float = 15) -> tuple[httpx.Response, Any]:
    try:
        async with client.stream("POST", url, json=json, headers={**HEADERS, **(headers or {})},
                                 timeout=timeout_s) as r:
            body = await read_capped(r, MAX_RESPONSE)
    except (httpx.HTTPError, ResponseTooLarge):
        raise NotifyError(f"{label} nicht erreichbar") from None
    try:
        data = orjson.loads(body) if body else None
    except orjson.JSONDecodeError:
        data = None
    return r, data


def _check_status(r: httpx.Response, data: Any, label: str) -> None:
    code = r.status_code
    if 200 <= code < 300:
        return
    if code == 429:
        raise NotifyError(f"{label}: zu viele Nachrichten", retry_after=_retry_after(r, data))
    if code in (401, 403):
        raise NotifyError(f"{label}: Zugang abgelehnt (Token prüfen)", permanent=True)
    if code == 404:
        raise NotifyError(f"{label}: Ziel nicht gefunden", permanent=True)
    if 300 <= code < 500:
        raise NotifyError(f"{label}: Anfrage abgelehnt (HTTP {code})", permanent=True)
    raise NotifyError(f"{label}: Serverfehler (HTTP {code})")


# ------------------------------------------------------------------ Telegram
async def telegram_call(token: str, method: str, payload: dict[str, Any], timeout_s: float = 15) -> Any:
    if not TOKEN_RE.fullmatch(token or ""):
        raise NotifyError("Telegram: Bot-Token fehlt oder ist ungültig", permanent=True)
    if not re.fullmatch(r"[A-Za-z]{3,40}", method, re.ASCII):
        raise NotifyError("Telegram: ungültige Methode", permanent=True)
    r, data = await _post(get_client(), f"{TELEGRAM_API}/bot{token}/{method}", "Telegram", payload,
                          timeout_s=timeout_s)
    if isinstance(data, dict) and data.get("ok") is True:
        return data.get("result")
    code = data.get("error_code") if isinstance(data, dict) else r.status_code
    if code == 429:
        raise NotifyError("Telegram: zu viele Nachrichten", retry_after=_retry_after(r, data))
    if code == 409:
        raise NotifyError("Telegram: Bot wird bereits anderweitig abgefragt (Webhook aktiv?)", conflict=True)
    if code in (401, 404):
        raise NotifyError("Telegram: Bot-Token ungültig", permanent=True)
    if code == 403:
        raise NotifyError("Telegram: Bot wurde im Chat blockiert", permanent=True)
    if code == 400:
        raise NotifyError("Telegram: Chat nicht gefunden oder Nachricht abgelehnt", permanent=True)
    raise NotifyError("Telegram: Serverfehler")


def telegram_html(msg: Message) -> str:
    esc = lambda s: html.escape(s, quote=True)  # noqa: E731
    head = f"<b>{esc(msg.title)}</b>"
    link = f'\n<a href="{esc(msg.url)}">Zum Angebot</a>' if msg.url else ""
    body = [esc(line) for line in msg.lines]
    while body and len(head) + sum(len(b) + 1 for b in body) + len(link) > 4000:
        body.pop()
    return "\n".join([head, *body]) + link


async def send_telegram(msg: Message, s: dict[str, Any]) -> None:
    token = await db.get_secret("telegram_bot_token")
    chat = await db.get_secret("telegram_chat_id")
    if not token or not chat:
        raise NotifyError("Telegram ist nicht verknüpft", permanent=True)
    await telegram_call(token, "sendMessage", {
        "chat_id": int(chat), "text": telegram_html(msg), "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    })


# ------------------------------------------------------------------ ntfy / Gotify / Discord
_PRIO_NTFY = {"low": 2, "default": 3, "high": 4}
_PRIO_GOTIFY = {"low": 2, "default": 5, "high": 8}


async def send_ntfy(msg: Message, s: dict[str, Any]) -> None:
    base = validate_base_url(s.get("ntfy_url") or "")
    topic = await db.get_secret("ntfy_topic")
    if not base or not TOPIC_RE.fullmatch(topic or ""):
        raise NotifyError("ntfy: Server oder Topic fehlt", permanent=True)
    token = await db.get_secret("ntfy_token")
    headers = {"Authorization": f"Bearer {token}"} if token and SIMPLE_TOKEN_RE.fullmatch(token) else {}
    payload: dict[str, Any] = {"topic": topic, "title": msg.title, "message": msg.text or msg.title,
                               "priority": _PRIO_NTFY.get(msg.priority, 3), "tags": ["moneybag"]}
    if msg.url:
        payload["click"] = msg.url
    r, data = await _post(get_client(), base + "/", "ntfy", payload, headers)
    _check_status(r, data, "ntfy")


async def send_gotify(msg: Message, s: dict[str, Any]) -> None:
    try:
        base = validate_base_url(s.get("gotify_url") or "")
    except ValueError:
        base = ""
    token = await db.get_secret("gotify_token")
    if not base or not token or not SIMPLE_TOKEN_RE.fullmatch(token):
        raise NotifyError("Gotify: Server oder Token fehlt", permanent=True)
    text = msg.text + (f"\n{msg.url}" if msg.url else "")
    payload: dict[str, Any] = {"title": msg.title, "message": text or msg.title,
                               "priority": _PRIO_GOTIFY.get(msg.priority, 5)}
    if msg.url:
        payload["extras"] = {"client::notification": {"click": {"url": msg.url}}}
    r, data = await _post(get_client(), base + "/message", "Gotify", payload, {"X-Gotify-Key": token})
    _check_status(r, data, "Gotify")


async def send_discord(msg: Message, s: dict[str, Any]) -> None:
    raw = await db.get_secret("discord_webhook")
    try:
        url = validate_discord(raw)
    except ValueError:
        raise NotifyError("Discord: Webhook fehlt oder ist ungültig", permanent=True) from None
    embed: dict[str, Any] = {"title": msg.title[:256], "description": msg.text[:4000], "color": 0xFF5F1F}
    if msg.url:
        embed["url"] = msg.url
    payload = {"username": "PriceScout", "embeds": [embed], "allowed_mentions": {"parse": []}}
    r, data = await _post(get_public_client(), url, "Discord", payload)
    _check_status(r, data, "Discord")


SENDERS = {"telegram": send_telegram, "ntfy": send_ntfy, "gotify": send_gotify, "discord": send_discord}


def enabled_channels(s: dict[str, Any]) -> list[str]:
    return [c for c in CHANNELS if s.get(f"notify_{c}")]


async def send(channel: str, msg: Message, s: dict[str, Any] | None = None) -> None:
    if channel not in SENDERS:
        raise NotifyError("Unbekannter Kanal", permanent=True)
    if s is None:
        s = await db.get_settings()
    try:
        await SENDERS[channel](msg, s)
    except ValueError:
        raise NotifyError(f"{LABELS[channel]}: Konfiguration ungültig", permanent=True) from None
