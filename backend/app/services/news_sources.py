import hashlib
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
from typing import Callable, Iterable

import requests
from bs4 import BeautifulSoup

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
)

HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

INVESTING_HEADERS = {
    **HEADERS,
    "Referer": "https://www.investing.com/",
    "Origin": "https://www.investing.com",
}


@dataclass
class NewsItem:
    source: str
    title: str
    url: str
    published_ts: int
    summary: str = ""

    @property
    def id(self) -> str:
        h = hashlib.sha1()
        h.update((self.source + "|" + self.url).encode("utf-8", "ignore"))
        return h.hexdigest()


def _safe_ts(struct_time) -> int:
    try:
        return int(time.mktime(struct_time))
    except Exception:
        return int(time.time())


def _clean_text(value: str) -> str:
    if not value:
        return ""
    return BeautifulSoup(value, "html.parser").get_text(" ", strip=True)


def _parse_time(value: object) -> int:
    if value is None:
        return int(time.time())
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 10_000_000_000:
            ts = int(ts / 1000)
        return ts
    text = str(value).strip()
    if not text:
        return int(time.time())
    if text.isdigit():
        ts = int(text)
        if ts > 10_000_000_000:
            ts = int(ts / 1000)
        return ts
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except Exception:
        pass
    for fmt in (
        "%Y%m%dT%H%M%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except Exception:
            continue
    return int(time.time())


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing {name}")
    return value


def fetch_alpha_vantage_news() -> list[NewsItem]:
    api_key = _require_env("ALPHAVANTAGE_API_KEY")
    tickers = os.getenv("ALPHAVANTAGE_TICKERS", "").strip()
    topics = os.getenv("ALPHAVANTAGE_TOPICS", "").strip()

    params: dict[str, str] = {
        "function": "NEWS_SENTIMENT",
        "apikey": api_key,
    }
    if tickers:
        params["tickers"] = tickers
    if topics:
        params["topics"] = topics

    r = requests.get("https://www.alphavantage.co/query", params=params, headers=HEADERS, timeout=20)
    r.raise_for_status()
    payload = r.json()
    items = payload.get("feed") or []

    out: list[NewsItem] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        link = (it.get("url") or "").strip()
        title = (it.get("title") or "").strip()
        if not link or not title:
            continue
        ts = _parse_time(it.get("time_published"))
        summary = _clean_text(it.get("summary") or "")
        out.append(NewsItem(source="alphavantage", title=title, url=link, published_ts=ts, summary=summary))
    return out


def default_sources() -> dict[str, Callable[[], list[NewsItem]]]:
    return {
        "alphavantage": fetch_alpha_vantage_news,
    }


STOP_TOKENS = {
    "US",
    "USA",
    "EU",
    "UK",
    "CEO",
    "CFO",
    "SEC",
    "ETF",
    "AI",
    "IPO",
    "EPS",
    "CPI",
    "GDP",
    "FOMC",
    "PMI",
    "WSJ",
    "FED",
    "ECB",
    "BOJ",
    "IMF",
    "OPEC",
    "BLS",
}

_TICKER_RE = re.compile(r"\$([A-Z]{1,6})\b|\(([A-Z]{1,6})\)|\b([A-Z]{2,6})\b")


def extract_tickers(text: str) -> set[str]:
    tickers: set[str] = set()
    for m in _TICKER_RE.finditer(text.upper()):
        cand = m.group(1) or m.group(2) or m.group(3)
        if not cand:
            continue
        if cand in STOP_TOKENS:
            continue
        if len(cand) < 2:
            continue
        tickers.add(cand)
    return tickers


_CACHE_LOCK = Lock()
_CACHE_TTL = int(os.getenv("NEWS_CACHE_TTL", "300"))
_CACHE: dict[str, object] = {
    "ts": 0,
    "items": [],
    "errors": {},
    "sources": [],
}


def _collect_news(sources: Iterable[str] | None = None) -> tuple[list[NewsItem], dict[str, str], list[str]]:
    registry = default_sources()
    if sources:
        chosen = [name for name in sources if name in registry]
    else:
        chosen = list(registry.keys())

    items: list[NewsItem] = []
    errors: dict[str, str] = {}
    for name in chosen:
        try:
            items.extend(registry[name]())
        except Exception as exc:
            errors[name] = str(exc)
            continue

    items.sort(key=lambda x: x.published_ts, reverse=True)
    return items, errors, chosen


def _refresh_cache() -> dict[str, object]:
    items, errors, sources = _collect_news()
    return {
        "ts": int(time.time()),
        "items": items,
        "errors": errors,
        "sources": sources,
    }


def _get_cached_news(refresh: bool = False) -> dict[str, object]:
    now = int(time.time())
    with _CACHE_LOCK:
        expired = now - int(_CACHE["ts"]) > _CACHE_TTL
        if refresh or expired or not _CACHE["items"]:
            _CACHE.update(_refresh_cache())
        return {
            "ts": _CACHE["ts"],
            "items": list(_CACHE["items"]),
            "errors": dict(_CACHE["errors"]),
            "sources": list(_CACHE["sources"]),
        }


def _serialize_item(item: NewsItem) -> dict[str, object]:
    tickers = sorted(
        extract_tickers(" ".join([item.title or "", item.summary or ""]).strip())
    )
    return {
        "id": item.id,
        "source": item.source,
        "title": item.title,
        "url": item.url,
        "published_ts": item.published_ts,
        "summary": item.summary,
        "tickers": tickers,
    }


def get_news_payload(
    sources: str | None = None,
    limit: int = 200,
    refresh: bool = False,
) -> dict[str, object]:
    cached = _get_cached_news(refresh=refresh)
    items: list[NewsItem] = cached["items"]  # type: ignore[assignment]
    errors: dict[str, str] = cached["errors"]  # type: ignore[assignment]
    all_sources: list[str] = cached["sources"]  # type: ignore[assignment]

    if sources:
        allow = {s.strip() for s in sources.split(",") if s.strip()}
        items = [it for it in items if it.source in allow]
        all_sources = [s for s in all_sources if s in allow]
        errors = {k: v for k, v in errors.items() if k in allow}

    limit = max(1, min(limit, 500))
    payload_items = [_serialize_item(it) for it in items[:limit]]

    return {
        "items": payload_items,
        "sources": all_sources,
        "errors": errors,
        "generated_ts": cached["ts"],
    }
