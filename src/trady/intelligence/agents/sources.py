"""Quellen fuer die Agenten: Nachrichten-Feeds und der Fear & Greed Index.

Alles, was hier hereinkommt, ist fremder Inhalt und wird nur als Daten behandelt.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Callable, Protocol

MAX_BYTES = 2_000_000
Fetch = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "trady/0.1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read(MAX_BYTES)


@dataclass(frozen=True)
class NewsItem:
    ts: int
    source: str
    title: str
    summary: str = ""
    url: str = ""

    @property
    def hash(self) -> str:
        return hashlib.sha256(f"{self.source}|{self.title}|{self.url}".encode()).hexdigest()


class NewsSource(Protocol):
    name: str

    def fetch(self) -> list[NewsItem]:
        ...


def _clean(text: str | None, limit: int) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _parse_time(text: str | None) -> int | None:
    if not text:
        return None
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)", text.strip())
    if m:       # Atom-Zeitstempel; Zeitzone wird als UTC gelesen (Genauigkeit auf Stunden reicht hier)
        return calendar.timegm(tuple(int(g) for g in m.groups()) + (0, 0, 0)) * 1000
    try:
        return int(parsedate_to_datetime(text.strip()).timestamp() * 1000)
    except (TypeError, ValueError):
        return None     # unlesbares Datum: der Aufrufer setzt den Abrufzeitpunkt ein


def parse_feed(name: str, raw: bytes, now: int) -> list[NewsItem]:
    """Liest RSS oder Atom. Meldungen ohne lesbares Datum bekommen den Abrufzeitpunkt."""
    root = ET.fromstring(raw)
    items = []
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in el:
            key = child.tag.rsplit("}", 1)[-1]
            text = "".join(child.itertext())
            if key == "link" and not text.strip():
                fields.setdefault("link", child.get("href", ""))
            else:
                fields.setdefault(key, text)
        title = _clean(fields.get("title"), 300)
        if not title:
            continue
        ts = _parse_time(fields.get("pubDate") or fields.get("published") or fields.get("updated") or fields.get("date"))
        items.append(NewsItem(min(ts or now, now), name, title,
                              _clean(fields.get("description") or fields.get("summary"), 500), fields.get("link", "").strip()))
    return items


class RssSource:
    def __init__(self, name: str, url: str, *, fetch: Fetch = http_get, clock: Callable[[], float] | None = None) -> None:
        import time

        self.name, self.url, self._fetch = name, url, fetch
        self._clock = clock or time.time

    def fetch(self) -> list[NewsItem]:
        return parse_feed(self.name, self._fetch(self.url), int(self._clock() * 1000))


class StaticNews:
    """Feste Meldungen, fuer Tests."""

    def __init__(self, name: str, items: list[NewsItem] | None = None) -> None:
        self.name, self.items = name, items or []

    def fetch(self) -> list[NewsItem]:
        return list(self.items)


class FearGreedSource:
    """Fear & Greed Index von alternative.me (oeffentlich, kein Schluessel). Wert 0 (Angst) bis 100 (Gier)."""

    URL = "https://api.alternative.me/fng/?limit=1"

    def __init__(self, *, fetch: Fetch = http_get) -> None:
        self._fetch = fetch

    def value(self) -> int:
        data = json.loads(self._fetch(self.URL).decode())
        value = int(data["data"][0]["value"])
        if not 0 <= value <= 100:
            raise ValueError(f"Fear & Greed ausserhalb 0-100: {value}")
        return value
