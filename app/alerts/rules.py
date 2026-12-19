"""Reine Auswertungslogik der Preisalarme – ohne I/O, vollständig testbar.

Ein Alarm hat Regeln (Zielpreis, Wieder-verfügbar, Preissturz in %, neuer Tiefstpreis) und
einen Zustand (letzte Beobachtung, Hysterese). `evaluate()` berechnet aus Zustand und neuer
Beobachtung den Folgezustand und die auszulösenden Ereignisse. Die Hysterese verhindert
Benachrichtigungs-Spam bei schwankenden Preisen.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

AVAILABLE = {"in_stock", "preorder"}
ERROR_THRESHOLD = 3          # Fehlermeldung erst nach so vielen Fehlschlägen in Folge
REFIRE_STEP = 0.01           # erneuter Zielpreis-Alarm erst bei weiteren ≥ 1 %
REARM_STEP = 0.02           # Zielpreis-Alarm erst wieder scharf, wenn der Preis ≥ 2 % über dem Ziel lag
OOS_CONFIRM = 2              # „ausverkauft“ erst nach 2 Prüfungen in Folge (schwankende Angebote)
STOCK_COOLDOWN = 6 * 3600    # „wieder lieferbar“ höchstens alle 6 h
IMPLAUSIBLE_DROP = 0.8       # > 80 % billiger: erst nach zweiter Prüfung melden (Extraktionsfehler?)
MAX_PRICE = 10_000_000


@dataclass
class Observation:
    price: float | None
    currency: str = ""
    avail: str = "unknown"    # in_stock | out_of_stock | preorder | unknown
    shop: str = ""
    url: str = ""
    name: str = ""


@dataclass
class Rules:
    target_price: float | None = None
    notify_stock: bool = True
    drop_pct: float | None = None
    notify_low: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Rules:
        return cls(
            target_price=_num(d.get("target_price")),
            notify_stock=bool(d.get("notify_stock", True)),
            drop_pct=_num(d.get("drop_pct")),
            notify_low=bool(d.get("notify_low", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"target_price": self.target_price, "notify_stock": self.notify_stock,
                "drop_pct": self.drop_pct, "notify_low": self.notify_low}


@dataclass
class Event:
    kind: str                 # target | target_again | stock | drop | low | error | recovered
    text: str


@dataclass
class Result:
    state: dict[str, Any]
    events: list[Event] = field(default_factory=list)
    recheck: bool = False     # Beobachtung bestätigen lassen (bald erneut prüfen)
    ok: bool = True


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and 0 < f <= MAX_PRICE else None


def money(value: float | None, currency: str = "EUR") -> str:
    if value is None:
        return "–"
    s = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €" if currency in ("", "EUR") else f"{s} {currency}"


def _fail(state: dict[str, Any], error: str) -> Result:
    state["fail_count"] = int(state.get("fail_count") or 0) + 1
    state["last_error"] = error
    events: list[Event] = []
    if state["fail_count"] >= ERROR_THRESHOLD and not state.get("error_notified"):
        state["error_notified"] = True
        events.append(Event("error", f"Prüfung schlägt seit {state['fail_count']} Versuchen fehl ({error})."))
    return Result(state, events, ok=False)


def evaluate(rules: Rules, prev: dict[str, Any], obs: Observation | None, error: str | None,
             now: int, default_currency: str = "EUR") -> Result:
    state = dict(prev)
    state["last_check"] = now
    if obs is None:
        return _fail(state, error or "Unbekannter Fehler")

    price = None if obs.price is None else _num(obs.price)
    if obs.price is not None and price is None:
        return _fail(state, "Kein gültiger Preis")
    if price is None and obs.avail != "out_of_stock":
        return _fail(state, "Kein Preis gefunden")

    currency = (obs.currency or default_currency).upper()
    if state.get("currency") and state["currency"] != currency:
        # Andere Währung: Preise nicht vergleichbar – Vergleichsbasis neu aufbauen
        for k in ("baseline", "lowest", "low_notified", "notified_price", "below", "price"):
            state.pop(k, None)
    state["currency"] = currency

    old_price = _num(state.get("price"))
    if price is not None and old_price and price < old_price * (1 - IMPLAUSIBLE_DROP):
        confirm = _num(state.get("confirm"))
        if confirm is None or abs(confirm - price) > 0.01:
            state["confirm"] = price
            return Result(state, [], recheck=True)
    state.pop("confirm", None)

    events: list[Event] = []
    if state.pop("error_notified", False):
        events.append(Event("recovered", "Die Prüfung funktioniert wieder."))
    state["fail_count"] = 0
    state["last_error"] = ""

    # Nur eindeutige Angaben zählen: „unbekannt“ (z. B. fehlende Angabe auf der Seite) ändert nichts
    prev_known = state.get("known_avail")
    if obs.avail == "out_of_stock":
        state["oos_count"] = int(state.get("oos_count") or 0) + 1
        if state["oos_count"] >= OOS_CONFIRM:
            state["known_avail"] = "out_of_stock"
    else:
        state["oos_count"] = 0   # nur ununterbrochene „ausverkauft“-Folgen zählen
        if obs.avail in AVAILABLE:
            state["known_avail"] = obs.avail
    available = obs.avail != "out_of_stock"
    if (rules.notify_stock and prev_known == "out_of_stock" and obs.avail in AVAILABLE
            and (state.get("stock_ts") is None or now - int(state["stock_ts"]) >= STOCK_COOLDOWN)):
        events.append(Event("stock", "Wieder lieferbar" if obs.avail == "in_stock" else "Wieder vorbestellbar"))
        state["stock_ts"] = now

    if price is not None and available:
        if rules.target_price is not None:
            notified = _num(state.get("notified_price"))
            if price <= rules.target_price:
                if not state.get("below") or notified is None:
                    events.append(Event("target", f"Zielpreis {money(rules.target_price, currency)} erreicht"))
                    state["below"], state["notified_price"] = True, price
                elif price <= notified * (1 - REFIRE_STEP):
                    events.append(Event("target_again", f"Weiter gefallen (zuvor {money(notified, currency)})"))
                    state["notified_price"] = price
            elif price > rules.target_price * (1 + REARM_STEP):
                # erst deutlich über dem Ziel wieder scharf schalten (kein Spam bei 99,99 / 100,01)
                state["below"], state["notified_price"] = False, None

        baseline = _num(state.get("baseline"))
        if baseline is None:
            state["baseline"] = price
        elif rules.drop_pct and price <= baseline * (1 - rules.drop_pct / 100):
            pct = (baseline - price) / baseline * 100
            events.append(Event("drop", f"Preis um {pct:.0f} % gefallen (zuvor {money(baseline, currency)})"))
            state["baseline"] = price

        lowest = _num(state.get("lowest"))
        # Bezug ist der zuletzt GEMELDETE Tiefstpreis: auch viele kleine Schritte lösen irgendwann aus
        low_ref = _num(state.get("low_notified")) or lowest
        if low_ref is not None and price <= low_ref * (1 - REFIRE_STEP) and rules.notify_low:
            events.append(Event("low", f"Neuer Tiefstpreis (bisher {money(lowest, currency)})"))
            state["low_notified"] = price
        if lowest is None:
            state["low_notified"] = price
        if lowest is None or price < lowest:
            state["lowest"], state["lowest_ts"] = price, now
    elif state.get("known_avail") == "out_of_stock":
        # Bestätigt ausverkauft: Zielpreis-Hysterese zurücksetzen, damit der Alarm bei Rückkehr erneut greift
        state["below"], state["notified_price"] = False, None

    state.update(price=price, avail=obs.avail or "unknown", shop=obs.shop[:120], offer_url=obs.url,
                 last_ok=now)
    return Result(state, events)
