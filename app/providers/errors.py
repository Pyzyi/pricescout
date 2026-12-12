"""Gemeinsame Fehlertypen der Provider."""
from __future__ import annotations


class RenderError(RuntimeError):
    """Eine Seite konnte vom Browser-Backend (Browser-Dienst oder Firecrawl) nicht gerendert werden."""
