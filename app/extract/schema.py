"""Hilfsfunktionen für schema.org-Daten (JSON-LD/Microdata), robust gegenüber den
vielen Abweichungen realer Shops."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

import orjson

_GTIN_RE = re.compile(r"^\d{8}$|^\d{12,14}$")


def types_of(obj: dict) -> set[str]:
    t = obj.get("@type", [])
    if not isinstance(t, list):
        t = [t]
    return {str(x).split("/")[-1].lower() for x in t if x}


def first(v: Any) -> Any:
    if isinstance(v, list):
        return v[0] if v else None
    return v


def text_of(v: Any) -> str:
    v = first(v)
    if v is None:
        return ""
    if isinstance(v, dict):
        return str(v.get("name") or v.get("@id") or "").strip()
    return re.sub(r"\s+", " ", str(v)).strip()


def image_of(v: Any) -> str:
    v = first(v)
    if isinstance(v, dict):
        v = v.get("url") or v.get("contentUrl") or v.get("@id")
    return str(v or "").strip()


def availability_of(v: Any) -> str:
    s = text_of(v).lower()
    if not s:
        return "unknown"
    if "instock" in s or "limitedavailability" in s or "onlineonly" in s or "instoreonly" in s:
        return "in_stock"
    if "outofstock" in s or "soldout" in s or "discontinued" in s:
        return "out_of_stock"
    if "preorder" in s or "presale" in s or "backorder" in s:
        return "preorder"
    return "unknown"


def clean_gtin(v: Any) -> str:
    s = re.sub(r"\D", "", text_of(v))
    return s if _GTIN_RE.match(s) else ""


def loads_lenient(raw: str) -> Any:
    raw = raw.strip()
    if not raw:
        return None
    try:
        return orjson.loads(raw)
    except orjson.JSONDecodeError:
        pass
    # Häufige Fehler in Shops: Kommentare, Steuerzeichen, Komma am Ende
    cleaned = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", cleaned)
    try:
        return json.loads(cleaned, strict=False)
    except (json.JSONDecodeError, ValueError):
        return None


def walk(obj: Any) -> Iterable[dict]:
    stack = [obj]
    seen = 0
    while stack and seen < 5000:
        cur = stack.pop()
        seen += 1
        if isinstance(cur, dict):
            yield cur
            stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            stack.extend(cur)
