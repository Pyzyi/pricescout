"""Auswahl des JavaScript-Renderers.

Reihenfolge: schlanker Browser-Dienst (Standard) -> vollständiges Firecrawl (optional).
Beide Backends folgen Weiterleitungen selbst; die finale Adresse wird deshalb hier erneut
geprüft und Ergebnisse interner Ziele werden verworfen.
"""
from __future__ import annotations

from ..security import UnsafeURLError, assert_public_url
from .browser import browser
from .errors import RenderError
from .firecrawl import firecrawl

_BACKENDS = (browser, firecrawl)


def renderer_available() -> bool:
    return any(b.available for b in _BACKENDS)


async def render(url: str) -> tuple[str, str]:
    """Rendert `url` mit dem ersten verfügbaren Backend; gibt (HTML, finale URL) zurück."""
    errors: list[str] = []
    for backend in _BACKENDS:
        if not backend.available:
            continue
        try:
            html, final = await backend.scrape(url)
        except RenderError as exc:
            errors.append(f"{backend.name}: {exc}")
            continue
        try:
            final = await assert_public_url(final or url)
        except UnsafeURLError as exc:
            raise RenderError(str(exc)) from exc
        return html, final
    raise RenderError("; ".join(errors) or "kein Browser-Dienst verfügbar")
