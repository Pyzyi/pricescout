"""Produktabgleich ohne KI: GTIN, Modellnummern und gewichtete Token-Ähnlichkeit."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from .models import Identity, Product

STOPWORDS = {
    # de
    "und", "oder", "mit", "für", "fur", "von", "der", "die", "das", "ein", "eine", "im", "in", "auf",
    "zu", "zum", "zur", "bei", "aus", "inkl", "inklusive", "neu", "neue", "neues", "kaufen", "günstig",
    "gunstig", "online", "shop", "preis", "preisvergleich", "angebot", "versand", "kostenlos", "gratis",
    "test", "vergleich", "farbe", "größe", "grosse", "stück", "stk", "set", "original", "top", "new",
    # en
    "and", "or", "with", "for", "the", "a", "an", "of", "by", "buy", "price", "deal", "sale", "free",
    "shipping", "edition", "version", "black", "white", "schwarz", "weiß", "weiss", "grau", "silber",
}

_MODEL_RE = re.compile(r"\b(?=[a-z0-9-]*\d)(?=[a-z0-9-]*[a-z])[a-z0-9]+(?:-[a-z0-9]+)*\b", re.I)
_UNIT_RE = re.compile(r"^\d+(gb|tb|mb|mah|w|kw|v|mm|cm|m|ml|l|g|kg|hz|mhz|ghz|zoll|inch|\")$", re.I)


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " ")
    return re.sub(r"[^a-z0-9\-\s.]", " ", text)


def tokens(text: str) -> list[str]:
    out = []
    for t in re.split(r"[\s|/,;:()\[\]]+", normalize(text)):
        t = t.strip(".-")
        if len(t) >= 2 and t not in STOPWORDS:
            out.append(t)
    return out


def model_numbers(text: str) -> set[str]:
    """Erkennt Modellbezeichner wie 'WH-1000XM5', 'SM-S918B', 'A2894'."""
    found = set()
    for m in _MODEL_RE.findall(normalize(text)):
        if _UNIT_RE.match(m) or len(m) < 3:
            continue
        found.add(m.replace("-", ""))
    return found


def units(text: str) -> set[str]:
    return {t for t in tokens(text) if _UNIT_RE.match(t)}


def similarity(a: str, b: str) -> float:
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    # Überdeckung bezogen auf die kürzere Menge – Shoptitel sind oft länger
    overlap = inter / min(len(ta), len(tb))
    jacc = inter / len(ta | tb)
    seq = SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    return round(0.55 * overlap + 0.25 * jacc + 0.20 * seq, 3)


def match_score(identity: Identity, product: Product, strict_gtin: bool = True) -> float:
    """0..1 – wie sicher ist es dasselbe Produkt?

    strict_gtin=False: abweichende GTIN schließt nicht aus (Portale führen teils
    andere Länder-EANs für dasselbe Produkt)."""
    if identity.gtin and product.gtin:
        if identity.gtin.lstrip("0") == product.gtin.lstrip("0"):
            return 1.0
        if strict_gtin:
            return 0.05
    ref = identity.best_query
    if not ref or not product.name:
        return 0.0
    score = similarity(ref, f"{product.brand} {product.name}")
    m_ref = model_numbers(ref) | ({identity.mpn.lower().replace("-", "")} if identity.mpn else set())
    m_prod = model_numbers(f"{product.name} {product.mpn} {product.sku}")
    if m_ref:
        if m_ref & m_prod:
            score = max(score, 0.75) + 0.2
        elif m_prod:
            score *= 0.55  # unterschiedliche Modellnummer -> wahrscheinlich anderes Produkt
    u_ref, u_prod = units(ref), units(product.name)
    if u_ref and u_prod and not (u_ref & u_prod):
        score *= 0.6  # z.B. 128GB vs 256GB
    if identity.brand and product.brand:
        if normalize(identity.brand).strip() in normalize(product.brand) or \
           normalize(product.brand).strip() in normalize(identity.brand):
            score += 0.05
        else:
            score *= 0.7
    return round(max(0.0, min(1.0, score)), 3)


def category_keywords(identity: Identity, max_words: int = 4) -> str:
    """Leitet generische Suchbegriffe für Alternativen ab (ohne Marke/Modell)."""
    if identity.category:
        last = identity.category.split(">")[-1].strip()
        if last:
            return last
    brand = set(tokens(identity.brand))
    models = model_numbers(identity.best_query)
    words = [
        t for t in tokens(identity.name or identity.query)
        if t not in brand and t.replace("-", "") not in models and not t.isdigit() and not _UNIT_RE.match(t)
    ]
    return " ".join(words[:max_words])
