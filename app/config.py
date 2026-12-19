"""Zentrale Konfiguration – ausschließlich über Umgebungsvariablen (12-Factor).

Alle Werte haben sichere Standardwerte, damit `docker compose up` ohne
weitere Anpassung funktioniert.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "on", "ja"}


def _int(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    try:
        v = int(os.getenv(name, default))
    except ValueError:
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _enabled(url: str) -> bool:
    return bool(url) and url.lower() not in {"off", "none", "false", "disabled", "0"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "/data")))

    # Browser-Dienst für JavaScript-Shops (Firecrawl playwright-service, ein Container).
    # "off" = deaktiviert -> Shops werden nur direkt abgerufen.
    browser_url: str = field(default_factory=lambda: os.getenv("BROWSER_URL", "http://browser:3000").rstrip("/"))
    browser_timeout: int = field(default_factory=lambda: _int("BROWSER_TIMEOUT", 25, 5, 120))
    browser_wait_ms: int = field(default_factory=lambda: _int("BROWSER_WAIT_MS", 750, 0, 10_000))
    browser_concurrency: int = field(default_factory=lambda: _int("BROWSER_CONCURRENCY", 3, 1, 16))

    # Vollständiges Firecrawl (optional, deutlich mehr RAM). "off" = deaktiviert.
    firecrawl_url: str = field(default_factory=lambda: os.getenv("FIRECRAWL_URL", "off").rstrip("/"))
    firecrawl_api_key: str = field(default_factory=lambda: os.getenv("FIRECRAWL_API_KEY", "local"))
    firecrawl_timeout: int = field(default_factory=lambda: _int("FIRECRAWL_TIMEOUT", 30, 5, 120))

    # SearXNG (self-hosted Meta-Suche)
    searxng_url: str = field(default_factory=lambda: os.getenv("SEARXNG_URL", "http://searxng:8080").rstrip("/"))

    # Suchanbieter: "searxng" (direkt, am schnellsten) oder "firecrawl" (/v2/search)
    search_provider: str = field(default_factory=lambda: os.getenv("SEARCH_PROVIDER", "searxng").lower())

    # Leistung
    max_concurrency: int = field(default_factory=lambda: _int("MAX_CONCURRENCY", 6, 1, 32))
    max_results: int = field(default_factory=lambda: _int("MAX_RESULTS", 12, 3, 40))
    cache_ttl_seconds: int = field(default_factory=lambda: _int("CACHE_TTL_SECONDS", 6 * 3600, 0, 7 * 86400))
    request_timeout: int = field(default_factory=lambda: _int("REQUEST_TIMEOUT", 15, 3, 60))
    max_upload_mb: int = field(default_factory=lambda: _int("MAX_UPLOAD_MB", 8, 1, 32))

    # Region
    language: str = field(default_factory=lambda: os.getenv("SEARCH_LANGUAGE", "de"))
    country: str = field(default_factory=lambda: os.getenv("SEARCH_COUNTRY", "de"))
    currency: str = field(default_factory=lambda: os.getenv("DEFAULT_CURRENCY", "EUR"))

    # Sicherheit
    app_password: str = field(default_factory=lambda: os.getenv("APP_PASSWORD", ""))
    app_secret: str = field(default_factory=lambda: os.getenv("APP_SECRET", ""))
    allow_private_urls: bool = field(default_factory=lambda: _bool("ALLOW_PRIVATE_URLS", False))
    rate_limit_per_minute: int = field(default_factory=lambda: _int("RATE_LIMIT_PER_MINUTE", 30, 1, 10_000))

    # OCR (Tesseract) – lokal, kein KI-Sprachmodell
    ocr_enabled: bool = field(default_factory=lambda: _bool("OCR_ENABLED", True))
    ocr_languages: str = field(default_factory=lambda: os.getenv("OCR_LANGUAGES", "deu+eng"))

    # Preisalarme (Intervalle in Minuten; Untergrenzen schützen NAS und Shops)
    watch_enabled: bool = field(default_factory=lambda: _bool("WATCH_ENABLED", True))
    watch_min_interval: int = field(default_factory=lambda: _int("WATCH_MIN_INTERVAL", 15, 5, 1440))
    watch_min_interval_product: int = field(default_factory=lambda: _int("WATCH_MIN_INTERVAL_PRODUCT", 60, 15, 1440))
    watch_concurrency: int = field(default_factory=lambda: _int("WATCH_CONCURRENCY", 2, 1, 8))
    watch_max: int = field(default_factory=lambda: _int("WATCH_MAX", 100, 1, 1000))
    watch_history_days: int = field(default_factory=lambda: _int("WATCH_HISTORY_DAYS", 180, 7, 3650))
    timezone: str = field(default_factory=lambda: os.getenv("TZ", "Europe/Berlin") or "Europe/Berlin")

    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())

    @property
    def browser_enabled(self) -> bool:
        return _enabled(self.browser_url)

    @property
    def firecrawl_enabled(self) -> bool:
        return _enabled(self.firecrawl_url)


settings = Settings()
