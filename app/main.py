"""PriceScout – selbst gehostete Preis- und Alternativensuche."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path

import orjson
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware

from . import __version__
from .alerts import scheduler as alerts
from .alerts.api import router as alerts_router
from .config import settings
from .db import db
from .identify import IdentifyError, identify, pytesseract, zxingcpp
from .llm import llm_ready
from .providers.browser import browser
from .providers.fetch import FetchError, safe_get_bytes
from .providers.firecrawl import firecrawl
from .providers.http import close_client
from .providers.searxng import searxng_health
from .security import BodySizeLimitMiddleware, SecurityMiddleware, UnsafeURLError, assert_public_url
from .services.alternatives import find_alternatives
from .services.offers import find_offers

logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pricescout")
# httpx/httpcore protokollieren auf INFO jede Anfrage-URL – inklusive Suchbegriffen.
for _noisy in ("httpx", "httpcore", "hpack"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

STATIC_DIR = Path(__file__).parent / "static"
SEARCH_TIMEOUT = 120


async def _housekeeping_loop() -> None:
    while True:
        with contextlib.suppress(Exception):
            await db.housekeeping()
        await asyncio.sleep(3600)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    db.open()
    task = asyncio.create_task(_housekeeping_loop())
    log.info("PriceScout %s gestartet (Browser-Dienst: %s, Firecrawl: %s, Suche: %s)", __version__,
             "an" if settings.browser_enabled else "aus",
             "an" if settings.firecrawl_enabled else "aus", settings.search_provider)
    if settings.search_provider == "firecrawl" and not settings.firecrawl_enabled:
        log.warning("SEARCH_PROVIDER=firecrawl, aber FIRECRAWL_URL ist nicht gesetzt – es wird SearXNG genutzt.")
    alerts.start()
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await alerts.stop()   # laufende Prüfungen beenden, bevor Client und DB geschlossen werden
    await close_client()
    db.close()


app = FastAPI(title="PriceScout", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(SecurityMiddleware)
# Upload-Limit + Formularfelder; greift vor dem Multipart-Parser
app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_upload_mb * 1024 * 1024 + 64 * 1024)


app.include_router(alerts_router)


# ------------------------------------------------------------------ System
@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"status": "ok"}


@app.get("/api/status")
async def status():
    br, fc, sx, llm = await asyncio.gather(browser.health(), firecrawl.health(), searxng_health(), llm_ready())
    ocr = False
    if pytesseract is not None and settings.ocr_enabled:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(pytesseract.get_tesseract_version)
            ocr = True
    return {
        "version": __version__,
        "browser": br or fc,      # JavaScript-Rendering verfügbar (Browser-Dienst oder Firecrawl)
        "browser_backend": "browser" if br else ("firecrawl" if fc else None),
        "searxng": sx,
        "llm": llm,
        "ocr": ocr,
        "barcode": zxingcpp is not None,
        "search_provider": settings.search_provider,
        "max_upload_mb": settings.max_upload_mb,
    }


# ------------------------------------------------------------------ Suche
def _sse(event: dict) -> bytes:
    return b"data: " + orjson.dumps(event) + b"\n\n"


async def _stream(mode: str, text: str | None, image: bytes | None, price_mode: str,
                  other_brands: bool) -> AsyncIterator[bytes]:
    started = time.perf_counter()
    s = await db.get_settings()
    limit = int(s.get("max_results") or settings.max_results)
    use_browser = bool(s.get("use_browser", True))
    use_llm = bool(s.get("llm_enabled"))
    raw_excl = (s.get("exclude_domains") or "").split(",")
    excluded = {d.strip().lower().removeprefix("www.") for d in raw_excl if d.strip()}
    portals = [p for p in ("geizhals", "idealo") if s.get(f"portal_{p}", True)]

    yield _sse({"type": "progress", "stage": "identify", "message": "Analysiere Eingabe …"})
    try:
        ident = await identify(text=text, image=image, use_browser=use_browser, allow_llm=use_llm)
    except (IdentifyError, UnsafeURLError) as exc:
        yield _sse({"type": "error", "message": str(exc)})
        yield _sse({"type": "done"})
        return
    except Exception as exc:
        # Nur der Fehlertyp: Meldungen können URLs/Suchbegriffe enthalten (Traceback nur bei DEBUG)
        log.error("Eingabe konnte nicht analysiert werden: %s", type(exc).__name__,
                  exc_info=log.isEnabledFor(logging.DEBUG))
        yield _sse({"type": "error", "message": "Die Eingabe konnte nicht analysiert werden."})
        yield _sse({"type": "done"})
        return
    yield _sse({"type": "identity", "identity": ident.to_dict()})

    gen = (find_offers(ident, limit, excluded, use_browser, portals) if mode == "offers"
           else find_alternatives(ident, limit, excluded, price_mode, other_brands, use_browser, use_llm,
                             portals))
    summary: dict | None = None
    try:
        async with asyncio.timeout(SEARCH_TIMEOUT):
            async for event in gen:
                if event.get("type") == "summary":
                    summary = event["summary"]
                    summary["duration_ms"] = int((time.perf_counter() - started) * 1000)
                yield _sse(event)
    except TimeoutError:
        yield _sse({"type": "error", "message": "Zeitlimit erreicht – Teilergebnisse werden angezeigt."})
    except Exception as exc:
        log.error("Suche fehlgeschlagen: %s", type(exc).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
        yield _sse({"type": "error", "message": "Bei der Suche ist ein interner Fehler aufgetreten."})
    finally:
        await gen.aclose()

    if summary is not None and s.get("history_enabled"):
        with contextlib.suppress(Exception):
            await db.history_add(mode, ident.best_query or ident.gtin, summary)
    log.info("Suche (%s) beendet in %d ms", mode, int((time.perf_counter() - started) * 1000))
    yield _sse({"type": "done"})


@app.post("/api/search")
async def search(
    mode: str = Form("offers"),
    query: str = Form(""),
    price_mode: str = Form("any"),
    other_brands: bool = Form(True),
    image: UploadFile | None = File(None),
):
    if mode not in {"offers", "alternatives"}:
        raise HTTPException(400, "Unbekannter Modus")
    data: bytes | None = None
    if image is not None and image.filename:
        max_bytes = settings.max_upload_mb * 1024 * 1024
        data = await image.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(413, f"Bild größer als {settings.max_upload_mb} MB")
        if not data:
            data = None
    if not data and not query.strip():
        raise HTTPException(400, "Bitte Link, Suchbegriff oder Bild angeben.")
    return StreamingResponse(
        _stream(mode, query, data, price_mode, other_brands),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------- Bild-Proxy
@app.get("/api/img")
async def image_proxy(u: str):
    """Lädt Produktbilder serverseitig, damit der Browser keine Verbindung zu
    Shops/Trackern aufbaut (IP-Schutz der Nutzer)."""
    try:
        url = await assert_public_url(u)
    except UnsafeURLError:
        raise HTTPException(400, "Ungültige Bild-URL") from None
    try:
        content, ctype = await safe_get_bytes(url, 3_000_000, "image/")
    except (FetchError, UnsafeURLError):
        raise HTTPException(404, "Kein Bild") from None
    if "svg" in ctype:  # SVG kann Skripte enthalten
        raise HTTPException(404, "Kein Bild")
    return Response(content, media_type=ctype, headers={"Cache-Control": "public, max-age=86400, immutable"})


# ------------------------------------------------------------ Einstellungen
class SettingsIn(BaseModel):
    history_enabled: bool | None = None
    history_retention_days: int | None = Field(None, ge=1, le=365)
    llm_enabled: bool | None = None
    openrouter_model: str | None = Field(None, max_length=120, pattern=r"^[\w.\-:/]+$")
    max_results: int | None = Field(None, ge=3, le=40)
    use_browser: bool | None = None
    exclude_domains: str | None = Field(None, max_length=2000)
    portal_geizhals: bool | None = None
    portal_idealo: bool | None = None


class SecretIn(BaseModel):
    openrouter_api_key: str = Field("", max_length=300)


@app.get("/api/settings")
async def get_settings():
    s = await db.get_settings()
    s["defaults"] = {"max_results": settings.max_results, "search_provider": settings.search_provider}
    return s


@app.put("/api/settings")
async def put_settings(body: SettingsIn):
    await db.update_settings(body.model_dump(exclude_none=True))
    return await get_settings()


@app.put("/api/settings/secret")
async def put_secret(body: SecretIn):
    await db.set_secret("openrouter_api_key", body.openrouter_api_key.strip())
    return {"openrouter_api_key_set": bool(body.openrouter_api_key.strip())}


# ------------------------------------------------------- Verlauf & Löschung
@app.get("/api/history")
async def history():
    return await db.history_list()


@app.delete("/api/history")
async def history_clear():
    await db.history_delete()
    return {"ok": True}


@app.delete("/api/history/{item_id}")
async def history_delete(item_id: int):
    await db.history_delete(item_id)
    return {"ok": True}


@app.delete("/api/cache")
async def cache_clear():
    return {"deleted": await db.cache_clear()}


@app.delete("/api/data")
async def wipe():
    """Art. 17 DSGVO: alle gespeicherten Daten (Verlauf, Cache, Einstellungen, Schlüssel, Preisalarme,
    Preisverläufe, Benachrichtigungsprotokoll und Telegram-Verknüpfung) löschen."""
    await db.wipe_all()
    return {"ok": True}


# ---------------------------------------------------------------- Frontend
class CachedStatic(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200:
            if path.endswith((".woff2", ".svg", ".png", ".ico")):
                resp.headers["Cache-Control"] = "public, max-age=2592000, immutable"
            else:
                resp.headers["Cache-Control"] = "public, max-age=300, must-revalidate"
        return resp


app.mount("/", CachedStatic(directory=STATIC_DIR, html=True), name="static")
