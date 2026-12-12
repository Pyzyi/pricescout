"""Robuste Preis-Erkennung für deutsche und internationale Schreibweisen."""
from __future__ import annotations

import re

CURRENCY_SYMBOLS = {
    "€": "EUR", "eur": "EUR", "euro": "EUR",
    "$": "USD", "usd": "USD", "us$": "USD",
    "£": "GBP", "gbp": "GBP",
    "chf": "CHF", "fr.": "CHF", "sfr": "CHF",
    "kr": "SEK", "sek": "SEK", "dkk": "DKK", "nok": "NOK",
    "zł": "PLN", "pln": "PLN", "kč": "CZK", "czk": "CZK",
    "¥": "JPY", "jpy": "JPY",
}

# Begrenzte Wiederholungen + Lookarounds: lineare Laufzeit auch bei langen Ziffernfolgen
_NUM = r"(?<![\d.,])(?:\d{1,3}(?:[.,\s  '’]\d{3}){1,3}|\d{1,8})(?:[.,]\d{1,2})?(?![\d])(?:,-|,–|\.-)?"
_CUR = r"(€|EUR|Euro|\$|USD|US\$|£|GBP|CHF|Fr\.|SFr|zł|PLN|Kč|CZK|SEK|DKK|NOK)"

PRICE_RE = re.compile(
    rf"(?:{_CUR}\s?(?P<n1>{_NUM}))|(?:(?P<n2>{_NUM})\s?{_CUR})",
    re.IGNORECASE,
)


def normalize_number(raw: str) -> float | None:
    """'1.299,99' -> 1299.99, '1,299.99' -> 1299.99, '19,-' -> 19.0"""
    if raw is None:
        return None
    s = str(raw).strip()
    s = re.sub(r"(,-|,–|\.-)$", "", s)
    s = re.sub(r"[\s  '’]", "", s)
    s = re.sub(r"[^\d.,]", "", s)
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        if len(tail) in (1, 2) and s.count(",") == 1:
            s = head.replace(",", "") + "." + tail
        else:
            s = s.replace(",", "")
    elif "." in s:
        head, _, tail = s.rpartition(".")
        if len(tail) == 3 or s.count(".") > 1:
            s = s.replace(".", "")
    try:
        value = float(s)
    except ValueError:
        return None
    if value <= 0 or value > 10_000_000:
        return None
    return round(value, 2)


def machine_number(raw) -> float | None:
    """Zahl aus maschinenlesbaren Quellen (schema.org, Meta-Tags, JSON): Punkt ist dort
    immer Dezimaltrenner. Nur echte Ziffernfolgen werden so gelesen, alles andere geht
    an normalize_number."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        s = str(raw or "").strip()
        if not re.fullmatch(r"\d{1,9}(?:\.\d+)?(?:[eE][+-]?\d{1,4})?", s):
            return normalize_number(s)
        value = float(s)
    if not (0 < value <= 10_000_000):
        return None
    return round(value, 2)


def normalize_currency(raw: str | None, default: str = "") -> str:
    if not raw:
        return default
    key = str(raw).strip().lower()
    if len(key) == 3 and key.isalpha():
        return key.upper()
    return CURRENCY_SYMBOLS.get(key, default)


def parse_price(text: str, default_currency: str = "") -> tuple[float | None, str]:
    """Findet den ersten Preis mit Währungsangabe in einem Text."""
    if not text:
        return None, ""
    text = text[:500]  # Preisangaben sind kurz; schützt vor Riesen-Attributen
    m = PRICE_RE.search(text)
    if m:
        cur_raw = m.group(1) or m.group(4)
        num = m.group("n1") or m.group("n2")
        return normalize_number(num), normalize_currency(cur_raw, default_currency)
    value = normalize_number(text) if re.fullmatch(r"[\d\s.,' ]+", text.strip()) else None
    return value, default_currency if value is not None else ""


def find_all_prices(text: str) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for m in PRICE_RE.finditer(text or ""):
        cur_raw = m.group(1) or m.group(4)
        num = normalize_number(m.group("n1") or m.group("n2"))
        if num is not None:
            out.append((num, normalize_currency(cur_raw)))
    return out
