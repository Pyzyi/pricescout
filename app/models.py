"""Datenmodelle (schlanke dataclasses statt schwerer ORM-Objekte)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Product:
    """Ein aus einer Seite extrahiertes Produkt-Angebot."""

    url: str
    name: str = ""
    brand: str = ""
    price: float | None = None
    currency: str = ""
    price_low: float | None = None
    price_high: float | None = None
    availability: str = ""        # in_stock | out_of_stock | preorder | unknown
    image: str = ""
    gtin: str = ""
    mpn: str = ""
    sku: str = ""
    category: str = ""
    shipping: float | None = None
    rating: float | None = None
    rating_count: int | None = None
    shop: str = ""
    source: str = ""              # jsonld | microdata | meta | heuristic
    confidence: float = 0.0       # 0..1 Vertrauen in die Preisextraktion
    match: float = 0.0            # 0..1 Übereinstimmung mit Suchprodukt
    related: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("related", None)
        return d


@dataclass
class Identity:
    """Was gesucht wird – abgeleitet aus Link, Text oder Bild."""

    query: str = ""
    name: str = ""
    brand: str = ""
    gtin: str = ""
    mpn: str = ""
    category: str = ""
    price: float | None = None
    currency: str = ""
    image: str = ""
    source_url: str = ""
    method: str = ""              # url | text | barcode | ocr | llm
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def best_query(self) -> str:
        if self.name:
            parts = [self.name]
            if self.brand and self.brand.lower() not in self.name.lower():
                parts.insert(0, self.brand)
            return " ".join(parts)
        return self.query
