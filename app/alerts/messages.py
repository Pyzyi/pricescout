"""Benachrichtigungstexte – kanalneutral; Escaping übernimmt der jeweilige Kanal."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

# Steuer- und Bidi-Zeichen aus Shop-Daten entfernen (Spoofing von Texten/Links)
_BIDI = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def clean_text(s: str, limit: int) -> str:
    s = _BIDI.sub("", s or "")
    s = "".join(ch if ch in "\n" or unicodedata.category(ch)[0] != "C" else " " for ch in s)
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def safe_link(url: str) -> str:
    """Nur http(s)-Links ohne Zugangsdaten werden in Nachrichten übernommen."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return ""
    if len(url) > 2000 or any(c in url for c in " \n\r\t\"'<>"):
        return ""
    return url


@dataclass
class Message:
    title: str
    lines: list[str] = field(default_factory=list)
    url: str = ""
    priority: str = "default"     # default | high | low
    test: bool = False            # Testnachrichten ignorieren Ruhezeiten

    def __post_init__(self) -> None:
        self.title = clean_text(self.title, 200)
        self.lines = [clean_text(x, 500) for x in self.lines if x][:10]
        self.url = safe_link(self.url)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Message:
        return cls(title=str(d.get("title", "")), lines=[str(x) for x in d.get("lines") or []],
                   url=str(d.get("url", "")), priority=str(d.get("priority", "default")),
                   test=bool(d.get("test", False)))
