"""OPTIONALE OpenRouter-Anbindung.

Wird nur verwendet, wenn
  * in den Einstellungen ausdrücklich aktiviert (Opt-in) UND
  * ein API-Key hinterlegt ist UND
  * die regelbasierten Verfahren (Barcode, OCR, JSON-LD) kein Ergebnis liefern.

Datenschutz: Es werden nur das hochgeladene Produktbild bzw. der Produktname
übertragen – keine IP-Adressen, keine Nutzerkennungen.
"""
from __future__ import annotations

import base64
import logging
import re

import httpx
import orjson

from .db import db
from .providers.http import get_client

log = logging.getLogger("pricescout.llm")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


class LLMUnavailable(RuntimeError):
    pass


async def _config() -> tuple[str, str]:
    s = await db.get_settings()
    if not s.get("llm_enabled"):
        raise LLMUnavailable("KI-Fallback ist deaktiviert")
    key = await db.get_secret("openrouter_api_key")
    if not key:
        raise LLMUnavailable("Kein OpenRouter API-Key hinterlegt")
    return key, s.get("openrouter_model") or "google/gemini-2.5-flash-lite"


async def _chat(messages: list[dict], max_tokens: int = 300) -> dict:
    key, model = await _config()
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        # Anbieter ohne Datenspeicherung bevorzugen
        "provider": {"data_collection": "deny"},
    }
    try:
        r = await get_client().post(
            OPENROUTER_URL, json=payload, timeout=40,
            headers={"Authorization": f"Bearer {key}", "X-Title": "PriceScout"},
        )
    except httpx.HTTPError as exc:
        raise LLMUnavailable("OpenRouter nicht erreichbar") from exc
    if r.status_code >= 400:
        raise LLMUnavailable(f"OpenRouter Fehler {r.status_code}")
    # Antworten von außen sind nicht vertrauenswürdig: jede Abweichung -> leeres Ergebnis
    try:
        content = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", str(content), re.S)
        data = orjson.loads(m.group(0)) if m else {}
    except (ValueError, LookupError, TypeError, AttributeError):
        return {}
    return data if isinstance(data, dict) else {}


async def identify_image(image_jpeg: bytes) -> dict:
    b64 = base64.b64encode(image_jpeg).decode()
    return await _chat([
        {"role": "system", "content": "Du identifizierst Produkte auf Fotos. Antworte nur mit JSON."},
        {"role": "user", "content": [
            {"type": "text", "text": 'Welches Produkt ist abgebildet? JSON: {"brand": "", "name": "", '
                                     '"model": "", "category": "", "gtin": ""}. Leere Strings, wenn unbekannt.'},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]},
    ])


async def suggest_alternatives(name: str, category: str, n: int = 6) -> list[str]:
    data = await _chat([
        {"role": "system", "content": "Du bist ein neutraler Produktberater. Antworte nur mit JSON."},
        {"role": "user", "content": f'Nenne {n} konkrete, aktuell erhältliche Alternativprodukte anderer '
                                    f'Hersteller zu "{name}" (Kategorie: {category or "unbekannt"}). '
                                    'JSON: {"alternatives": ["Marke Modell", ...]}'},
    ], max_tokens=400)
    alts = data.get("alternatives") or []
    return [str(a)[:120] for a in alts if isinstance(a, str)][:n]


async def llm_ready() -> bool:
    try:
        await _config()
        return True
    except LLMUnavailable:
        return False
