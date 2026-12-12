"""Ermittelt aus Link, Text oder Bild, WAS gesucht werden soll.

Bilder werden ausschließlich im Arbeitsspeicher verarbeitet und nie
gespeichert (Datenminimierung). EXIF-/GPS-Daten werden nicht ausgewertet.
"""
from __future__ import annotations

import asyncio
import io
import logging
import re
import warnings
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from .config import settings
from .llm import LLMUnavailable, identify_image
from .models import Identity
from .providers.fetch import FetchError, fetch_product, safe_get_bytes

log = logging.getLogger("pricescout.identify")

Image.MAX_IMAGE_PIXELS = 40_000_000  # Schutz vor Dekompressionsbomben
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".heic")
URL_RE = re.compile(r"^(https?://)?([a-z0-9-]+\.)+[a-z]{2,}(/\S*)?$", re.I)
GTIN_RE = re.compile(r"^\d{8}$|^\d{12,14}$")

try:  # Barcode-Erkennung (EAN/UPC/QR) – rein algorithmisch
    import zxingcpp  # type: ignore
except ImportError:  # pragma: no cover
    zxingcpp = None

try:  # OCR – Tesseract (klassische Texterkennung, kein Sprachmodell)
    import pytesseract  # type: ignore
except ImportError:  # pragma: no cover
    pytesseract = None


class IdentifyError(ValueError):
    pass


def gtin_valid(code: str) -> bool:
    if not GTIN_RE.match(code):
        return False
    digits = [int(c) for c in code]
    check = digits.pop()
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits)))
    return (10 - total % 10) % 10 == check


def looks_like_url(text: str) -> bool:
    t = text.strip()
    if re.match(r"^https?://\S+$", t, re.I):
        return True
    return bool(URL_RE.match(t))


def is_image_url(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(IMAGE_EXT)


# ----------------------------------------------------------------------- Bilder
def _load_image(data: bytes) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(data))  # liest nur den Header
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise IdentifyError("Bild hat zu viele Pixel.") from exc
    except Exception as exc:
        raise IdentifyError("Bild konnte nicht gelesen werden.") from exc
    try:
        img.draft("RGB", (2000, 2000))  # JPEG direkt verkleinert dekodieren
        img.thumbnail((2000, 2000))     # erst verkleinern, dann konvertieren (Speicher)
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as exc:
        raise IdentifyError("Bild konnte nicht gelesen werden.") from exc
    return img


def _barcodes(img: Image.Image) -> list[str]:
    if zxingcpp is None:
        return []
    codes = []
    for r in zxingcpp.read_barcodes(img):
        txt = (r.text or "").strip()
        if GTIN_RE.match(txt) and gtin_valid(txt):
            codes.append(txt)
    return codes


_OCR_NOISE = re.compile(r"^[\W\d_]+$")


def _ocr(img: Image.Image) -> str:
    if pytesseract is None or not settings.ocr_enabled:
        return ""
    gray = ImageOps.autocontrast(ImageOps.grayscale(img))
    try:
        text = pytesseract.image_to_string(gray, lang=settings.ocr_languages, timeout=20)
    except Exception as exc:  # Tesseract fehlt oder Sprache nicht installiert
        log.info("OCR nicht verfügbar: %s", type(exc).__name__)
        return ""
    lines = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip(" -|_.,;:")
        letters = sum(c.isalpha() for c in line)
        if len(line) >= 3 and letters >= 3 and not _OCR_NOISE.match(line) and letters / len(line) > 0.5:
            lines.append(line)
    # Die prägnantesten Zeilen (Marke/Modell stehen meist oben und sind kurz)
    return " ".join(lines[:4])[:160]


def _to_jpeg(img: Image.Image) -> bytes:
    small = img.copy()
    small.thumbnail((1024, 1024))
    buf = io.BytesIO()
    small.save(buf, format="JPEG", quality=85)  # neues JPEG -> keine EXIF-Daten
    return buf.getvalue()


async def identify_image_bytes(data: bytes, allow_llm: bool = True) -> Identity:
    img = await asyncio.to_thread(_load_image, data)
    ident = Identity(method="barcode")

    codes = await asyncio.to_thread(_barcodes, img)
    if codes:
        ident.gtin = codes[0]
        ident.query = codes[0]
        ident.notes.append(f"Barcode erkannt: {codes[0]}")
        return ident

    text = await asyncio.to_thread(_ocr, img)
    meaningful = [w for w in re.findall(r"[A-Za-zÄÖÜäöüß0-9\-]{3,}", text)]
    if len(meaningful) >= 2:
        ident.method = "ocr"
        ident.query = text
        ident.notes.append("Text im Bild erkannt (OCR)")

    if (len(meaningful) < 3) and allow_llm:
        try:
            res = await identify_image(await asyncio.to_thread(_to_jpeg, img))
            name = " ".join(str(res.get(k) or "") for k in ("name", "model")).strip()
            if name or res.get("gtin"):
                ident.method = "llm"
                ident.brand = str(res.get("brand") or "")[:80]
                ident.name = name[:200]
                ident.category = str(res.get("category") or "")[:80]
                gtin = re.sub(r"\D", "", str(res.get("gtin") or ""))
                ident.gtin = gtin if gtin_valid(gtin) else ""
                ident.query = ident.best_query or ident.gtin
                ident.notes.append("Produkt per KI (OpenRouter) erkannt")
        except LLMUnavailable as exc:
            ident.notes.append(f"KI-Fallback nicht genutzt: {exc}")

    if not ident.query:
        raise IdentifyError(
            "Auf dem Bild wurde weder ein Barcode noch lesbarer Text gefunden. "
            "Tipp: Barcode/Typenschild fotografieren oder in den Einstellungen den KI-Fallback aktivieren."
        )
    return ident


async def download_image(url: str, max_bytes: int) -> bytes:
    try:
        data, _ = await safe_get_bytes(url, max_bytes, "image/")
    except FetchError as exc:
        raise IdentifyError(f"Bild konnte nicht geladen werden ({exc}).") from exc
    return data


# ------------------------------------------------------------------ Einstieg
async def identify(text: str | None = None, image: bytes | None = None,
                   use_firecrawl: bool = True, allow_llm: bool = True) -> Identity:
    if image:
        return await identify_image_bytes(image, allow_llm)

    text = (text or "").strip()
    if not text:
        raise IdentifyError("Bitte Link, Suchbegriff oder Bild angeben.")
    if len(text) > 2048:
        raise IdentifyError("Eingabe zu lang.")

    digits = re.sub(r"[\s-]", "", text)
    if GTIN_RE.match(digits):
        return Identity(query=digits, gtin=digits if gtin_valid(digits) else "", method="text",
                        notes=["EAN/GTIN erkannt"] if gtin_valid(digits) else [])

    if looks_like_url(text):
        if is_image_url(text):
            data = await download_image(text, settings.max_upload_mb * 1024 * 1024)
            return await identify_image_bytes(data, allow_llm)
        try:
            p = await fetch_product(text, use_firecrawl=use_firecrawl)
        except FetchError as exc:
            raise IdentifyError(f"Seite konnte nicht gelesen werden ({exc}).") from exc
        if not p.name:
            raise IdentifyError("Auf der Seite wurde kein Produkt gefunden.")
        return Identity(
            query=p.name, name=p.name, brand=p.brand, gtin=p.gtin, mpn=p.mpn, category=p.category,
            price=p.price, currency=p.currency, image=p.image, source_url=p.url, method="url",
            notes=[f"Produktdaten via {p.source or 'Seitentitel'} erkannt"],
        )

    return Identity(query=text[:200], name=text[:200], method="text")
