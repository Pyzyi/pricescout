"""REST-API der Preisalarme und Benachrichtigungen.

Alle schreibenden Endpunkte sind POST/PUT/PATCH/DELETE unter /api/ und damit durch den
CSRF-Schutz der SecurityMiddleware abgedeckt. Geheimnisse werden nie zurückgegeben.
"""
from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..db import db
from ..security import RateLimiter, UnsafeURLError, assert_public_url, client_id
from . import scheduler, store, telegram
from .channels import (
    CHANNELS,
    LABELS,
    SIMPLE_TOKEN_RE,
    TOKEN_RE,
    TOPIC_RE,
    NotifyError,
    send,
    validate_base_url,
    validate_discord,
)
from .messages import Message, clean_text
from .observe import IDENTITY_FIELDS

router = APIRouter(prefix="/api")
action_limiter = RateLimiter(20)     # Jetzt prüfen, Test-Nachrichten, Verknüpfen
Price = Annotated[float, Field(gt=0, le=10_000_000, allow_inf_nan=False)]
_HM = r"^([01]\d|2[0-3]):[0-5]\d$"


def _limit(request: Request) -> None:
    if not action_limiter.allow(client_id(request)):
        raise HTTPException(429, "Zu viele Anfragen – bitte kurz warten.")


# ------------------------------------------------------------------ Modelle
class RulesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_price: Price | None = None
    notify_stock: bool = True
    drop_pct: Annotated[float, Field(ge=1, le=90, allow_inf_nan=False)] | None = None
    notify_low: bool = False


class IdentityIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    query: str = Field("", max_length=300)
    name: str = Field("", max_length=300)
    brand: str = Field("", max_length=100)
    gtin: str = Field("", pattern=r"^(\d{8}|\d{12,14})?$")
    mpn: str = Field("", max_length=80)
    category: str = Field("", max_length=120)
    image: str = Field("", max_length=2000)

    @field_validator("image")
    @classmethod
    def _img(cls, v: str) -> str:
        return v if v.startswith(("http://", "https://")) else ""


class WatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    kind: Literal["url", "product"]
    url: str = Field("", max_length=2048)
    identity: IdentityIn | None = None
    rules: RulesIn = RulesIn()
    interval_min: int = Field(60, ge=5, le=1440)
    enabled: bool = True


class WatchPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=120)
    rules: RulesIn | None = None
    interval_min: int | None = Field(None, ge=5, le=1440)
    enabled: bool | None = None


def _public(w: dict[str, Any], spark: list[float] | None = None) -> dict[str, Any]:
    st = w["state"]
    keep = ("price", "currency", "avail", "known_avail", "shop", "offer_url", "lowest", "lowest_ts", "baseline",
            "last_check", "last_ok", "fail_count", "last_error", "below")
    out = {k: v for k, v in w.items() if k != "state"}
    out["state"] = {k: st.get(k) for k in keep}
    if spark is not None:
        out["spark"] = spark
    return out


# ------------------------------------------------------------------ Alarme
@router.get("/watches")
async def watches_list():
    sparks = await store.sparklines()
    return {"watches": [_public(w, sparks.get(w["id"], [])) for w in await store.list_all()],
            "scheduler": scheduler.status()}


@router.post("/watches", status_code=201)
async def watches_create(body: WatchIn, request: Request):
    _limit(request)   # jeder neue Alarm wird sofort geprüft
    name = clean_text(body.name, 120)
    if not name:
        raise HTTPException(400, "Bitte einen Namen angeben.")
    url, identity = "", {}
    if body.kind == "url":
        try:
            url = await assert_public_url(body.url)
        except UnsafeURLError as exc:
            raise HTTPException(400, str(exc)) from None
    else:
        ident = body.identity or IdentityIn(query=name)
        identity = {k: clean_text(getattr(ident, k), 300) for k in IDENTITY_FIELDS if k != "image"}
        identity["image"] = ident.image
        if not (identity["name"] or identity["query"] or identity["gtin"]):
            raise HTTPException(400, "Produkt fehlt.")
    if body.interval_min not in store.INTERVALS:
        raise HTTPException(400, "Ungültiges Intervall.")
    try:
        w = await store.create(name, body.kind, url, identity, body.rules.model_dump(), body.interval_min,
                               body.enabled)
    except store.LimitError as exc:
        raise HTTPException(409, str(exc)) from None
    scheduler.check_wake.set()
    return _public(w, [])


@router.patch("/watches/{wid}")
async def watches_patch(wid: int, body: WatchPatch):
    fields = body.model_dump(exclude_none=True)
    if "name" in fields:
        fields["name"] = clean_text(fields["name"], 120)
        if not fields["name"]:
            raise HTTPException(400, "Bitte einen Namen angeben.")
    if "interval_min" in fields and fields["interval_min"] not in store.INTERVALS:
        raise HTTPException(400, "Ungültiges Intervall.")
    if body.rules is not None:   # nur übergebene Regeln ändern, andere behalten
        fields["rules"] = body.rules.model_dump(exclude_unset=True)
    w = await store.update(wid, fields)
    if w is None:
        raise HTTPException(404, "Alarm nicht gefunden.")
    scheduler.check_wake.set()
    return _public(w)


@router.delete("/watches/{wid}")
async def watches_delete(wid: int):
    if not await store.delete(wid):
        raise HTTPException(404, "Alarm nicht gefunden.")
    return {"ok": True}


@router.post("/watches/{wid}/check", status_code=202)
async def watches_check(wid: int, request: Request):
    _limit(request)
    result = await store.request_check(wid)
    if result == "missing":
        raise HTTPException(404, "Alarm nicht gefunden.")
    if result == "disabled":
        raise HTTPException(409, "Alarm ist pausiert.")
    if result == "cooldown":
        raise HTTPException(429, "Gerade erst geprüft – bitte eine Minute warten.")
    scheduler.check_wake.set()
    return {"ok": True, "status": result}


@router.get("/watches/{wid}/history")
async def watches_history(wid: int, days: int = 90):
    if await store.get(wid) is None:
        raise HTTPException(404, "Alarm nicht gefunden.")
    return {"points": await store.history(wid, max(1, min(days, 3650)))}


# ------------------------------------------------------------------ Benachrichtigungen
class NotifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notify_telegram: bool | None = None
    notify_ntfy: bool | None = None
    notify_gotify: bool | None = None
    notify_discord: bool | None = None
    ntfy_url: str | None = Field(None, max_length=2048)
    gotify_url: str | None = Field(None, max_length=2048)
    telegram_commands: bool | None = None
    notify_errors: bool | None = None
    quiet_enabled: bool | None = None
    quiet_start: str | None = Field(None, pattern=_HM)
    quiet_end: str | None = Field(None, pattern=_HM)
    watch_default_interval: int | None = None


SECRET_NAMES = ("telegram_bot_token", "ntfy_topic", "ntfy_token", "gotify_token", "discord_webhook")


class SecretIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Literal["telegram_bot_token", "ntfy_topic", "ntfy_token", "gotify_token", "discord_webhook"]
    value: str = Field("", max_length=600)


class TestIn(BaseModel):
    channel: Literal["telegram", "ntfy", "gotify", "discord"]


async def _notify_state() -> dict[str, Any]:
    s = await db.get_settings()
    out: dict[str, Any] = {k: s[k] for k in NotifyIn.model_fields if k in s}
    for name in SECRET_NAMES:
        out[f"{name}_set"] = bool(await db.get_secret(name))
    out["telegram_bot_username"] = s.get("telegram_bot_username") or ""
    out["telegram_linked"] = bool(await db.get_secret("telegram_chat_id"))
    out["telegram_link_pending"] = await telegram.get_link() is not None
    out["telegram_status"] = telegram.state()
    out["channels"] = [{"id": c, "label": LABELS[c]} for c in CHANNELS]
    out["intervals"] = store.INTERVALS
    return out


@router.get("/notify")
async def notify_get():
    return await _notify_state()


@router.put("/notify")
async def notify_put(body: NotifyIn):
    values = body.model_dump(exclude_none=True)
    try:
        for key in ("ntfy_url", "gotify_url"):
            if key in values:
                values[key] = validate_base_url(values[key])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if "watch_default_interval" in values and values["watch_default_interval"] not in store.INTERVALS:
        raise HTTPException(400, "Ungültiges Intervall.")
    await db.update_settings(values)
    telegram.wake.set()
    return await _notify_state()


@router.put("/notify/secret")
async def notify_secret(body: SecretIn, request: Request):
    value = body.value.strip()
    name = body.name
    if value:
        if name == "telegram_bot_token" and not TOKEN_RE.fullmatch(value):
            raise HTTPException(400, "Das sieht nicht wie ein Bot-Token von @BotFather aus.")
        if name == "ntfy_topic" and not TOPIC_RE.fullmatch(value):
            raise HTTPException(400, "Topic: nur Buchstaben, Ziffern, - und _ (max. 64).")
        if name in ("ntfy_token", "gotify_token") and not SIMPLE_TOKEN_RE.fullmatch(value):
            raise HTTPException(400, "Ungültiger Token.")
        if name == "discord_webhook":
            try:
                value = validate_discord(value)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
    if name == "telegram_bot_token":
        username = ""
        if value:
            _limit(request)
            try:
                username = await telegram.bot_info(value)
            except NotifyError as exc:
                raise HTTPException(400, exc.message) from None
        if value != await db.get_secret("telegram_bot_token"):
            await telegram.unlink()   # neuer Bot -> alte Verknüpfung ist ungültig
        await db.update_settings({"telegram_bot_username": username})
        await db.set_secret(name, value)
        telegram.wake.set()
    else:
        await db.set_secret(name, value)
    return await _notify_state()


@router.post("/notify/test")
async def notify_test(body: TestIn, request: Request):
    _limit(request)
    msg = Message(title="PriceScout: Testnachricht", lines=[
        "Benachrichtigungen funktionieren.", time.strftime("Gesendet um %H:%M Uhr")], test=True)
    try:
        await send(body.channel, msg)
    except NotifyError as exc:
        raise HTTPException(502, exc.message) from None
    return {"ok": True}


@router.post("/notify/telegram/link")
async def telegram_link(request: Request):
    _limit(request)
    s = await db.get_settings()
    if not await db.get_secret("telegram_bot_token"):
        raise HTTPException(400, "Zuerst den Bot-Token speichern.")
    if not s.get("notify_telegram"):
        await db.update_settings({"notify_telegram": True})
    try:
        url, expires = await telegram.create_link(s.get("telegram_bot_username") or "")
    except NotifyError as exc:
        raise HTTPException(400, exc.message) from None
    return {"url": url, "expires": expires}


@router.delete("/notify/telegram/link")
async def telegram_unlink():
    await telegram.unlink()
    return await _notify_state()


@router.get("/notify/log")
async def notify_log():
    return {"items": await store.outbox_log()}

