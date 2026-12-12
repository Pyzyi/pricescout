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

# Zusätze, die eine eigene Produktlinie bezeichnen (IronWolf vs. IronWolf Pro, Red vs. Red Plus)
VARIANT_WORDS = {"pro", "plus", "max", "mini", "ultra", "lite", "air", "se", "xl", "xs", "neo", "fe", "edge", "evo"}

_MODEL_RE = re.compile(r"\b(?=[a-z0-9-]*\d)(?=[a-z0-9-]*[a-z])[a-z0-9]+(?:-[a-z0-9]+)*\b", re.I)
_UNITS = "tb|gb|mb|mah|kw|w|v|mm|cm|ml|m|l|kg|g|ghz|mhz|hz|zoll|inch"
_UNIT_RE = re.compile(rf"^\d+(?:\.\d+)?(?:{_UNITS}|\")$", re.I)
# "4 TB" -> "4tb", "3,5 Zoll" -> "3.5zoll" (Shops schreiben Einheiten mal mit, mal ohne Leerzeichen)
_YEAR_RE = re.compile(r"^(?:19|20)\d\d$")  # Jahreszahlen sind keine Modellnummern
_DECIMAL_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")
_SPACED_UNIT_RE = re.compile(rf"(?<=\d)\s+(?=(?:{_UNITS})\b)", re.I)
# Messwerte für den Variantenvergleich; Datenraten ("6 Gb/s") sind keine Kapazität
_SPEC_RE = re.compile(rf"(?<![\w.])(\d+(?:\.\d+)?)\s?({_UNITS})(?![a-z0-9])(?!\s*/\s*s)", re.I)
_SPEC_DIM: dict[str, tuple[str, float]] = {
    "tb": ("byte", 1000), "gb": ("byte", 1), "mb": ("byte", 0.001),
    "mah": ("mah", 1), "kw": ("watt", 1000), "w": ("watt", 1), "v": ("volt", 1),
    "mm": ("length", 1), "cm": ("length", 10), "m": ("length", 1000),
    "ml": ("volume", 1), "l": ("volume", 1000), "g": ("mass", 1), "kg": ("mass", 1000),
    "hz": ("freq", 1), "mhz": ("freq", 1e6), "ghz": ("freq", 1e9), "zoll": ("inch", 1), "inch": ("inch", 1),
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = text.lower().replace("&", " ")
    text = _SPACED_UNIT_RE.sub("", _DECIMAL_COMMA_RE.sub(".", text))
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


def specs(text: str) -> dict[str, set[float]]:
    """Messwerte je Größe, vereinheitlicht: '4 TB' und '4000GB' -> {'byte': {4000.0}}."""
    text = _DECIMAL_COMMA_RE.sub(".", (text or "").lower())
    out: dict[str, set[float]] = {}
    for value, unit in _SPEC_RE.findall(text):
        dim, factor = _SPEC_DIM[unit.lower()]
        out.setdefault(dim, set()).add(round(float(value) * factor, 3))
    return out


def specs_conflict(ref: str, other: str) -> bool:
    """True, wenn sich die Texte in einem Messwert widersprechen (z. B. 4 TB vs. 2 TB).

    Ein Widerspruch liegt nur vor, wenn dem Treffer ein gesuchter Wert fehlt UND er einen
    anderen Wert derselben Größe nennt. Zusätzliche Angaben (Cache "256MB") oder fehlende
    Angaben im Titel schließen nicht aus."""
    a, b = specs(ref), specs(other)
    return any((a[dim] - b[dim]) and (b[dim] - a[dim]) for dim in a.keys() & b.keys())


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
    # Variante prüfen – auch anhand der Adresse, falls der Titel die Kapazität nicht nennt
    slug = product.url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").replace("_", " ")
    described = f"{product.name} {slug}"
    if specs_conflict(ref, described):
        score = min(score * 0.5, 0.3)  # andere Variante (4 TB vs. 2 TB, 128 GB vs. 256 GB) -> verwerfen
    elif specs_match(ref, described):
        # Gesuchte Kapazität/Größe bestätigt. Shoptitel lassen Gattungswörter ("Festplatte", "CMR")
        # oft weg; stimmen zusätzlich Marke + Produktlinie und alle reinen Zahlen ("iPhone 15"),
        # ist es sicher dasselbe Produkt.
        score += 0.1
        ref_toks = tokens(ref)
        lead = [t for t in ref_toks if not any(c.isdigit() for c in t)][:2]
        nums = {t for t in ref_toks if t.isdigit()}
        prod_toks = set(tokens(f"{product.brand} {product.name}"))
        if len(lead) == 2 and set(lead) <= prod_toks and nums <= prod_toks:
            score = max(score, 0.65)
    ref_set, prod_set = set(tokens(ref)), set(tokens(product.name))
    ref_nums = {t for t in ref_set if t.isdigit() and not _YEAR_RE.match(t)}
    prod_nums = {t for t in prod_set if t.isdigit() and not _YEAR_RE.match(t)}
    if (ref_nums - prod_nums) and (prod_nums - ref_nums):
        score = min(score * 0.5, 0.4)  # andere Modellnummer (iPhone 14 vs. 15) -> verwerfen
    if (ref_set ^ prod_set) & VARIANT_WORDS:
        score = min(score * 0.75, 0.55)  # andere Produktlinie ("Pro" nur auf einer Seite) -> höchstens unsicher
    if identity.brand and product.brand:
        if normalize(identity.brand).strip() in normalize(product.brand) or \
           normalize(product.brand).strip() in normalize(identity.brand):
            score += 0.05
        else:
            score *= 0.7
    return round(max(0.0, min(1.0, score)), 3)


def specs_match(ref: str, other: str) -> bool:
    """True, wenn alle gesuchten Messwerte im Treffer genannt werden (mindestens einer)."""
    a, b = specs(ref), specs(other)
    common = a.keys() & b.keys()
    return bool(common) and all(a[dim] <= b[dim] for dim in common)


def search_text(text: str) -> str:
    """Bereinigt eine Suchanfrage: '4 TB' -> '4TB', Satzzeichen raus, Leerraum zusammenfassen."""
    text = _SPACED_UNIT_RE.sub("", text or "")
    text = re.sub(r"(?<!\d)[,;|]+|[,;|]+(?!\d)", " ", text)
    return " ".join(text.split())


def relaxed_queries(query: str, max_variants: int = 2) -> list[str]:
    """Kürzere Varianten für Suchen ohne Treffer: entfernt von hinten allgemeine Wörter
    ('Festplatte', 'CMR'), behält aber Marke (erstes Wort), Messwerte und Modellnummern."""
    words = search_text(query).split()
    out: list[str] = []
    while len(out) < max_variants:
        idx = next((i for i in range(len(words) - 1, 0, -1)
                    if not any(c.isdigit() for c in words[i])), None)
        if idx is None or len(words) <= 3:
            break
        words = words[:idx] + words[idx + 1:]
        out.append(" ".join(words))
    return out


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
