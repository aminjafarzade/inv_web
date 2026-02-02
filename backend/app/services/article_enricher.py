import json
import os
import time
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .gemini_client import GeminiError, summarize_and_translate
from .news_sources import HEADERS, INVESTING_HEADERS

ARTICLE_CACHE_TTL = int(os.getenv("ARTICLE_CACHE_TTL", "3600"))
ARTICLE_TEXT_LIMIT = int(os.getenv("ARTICLE_TEXT_LIMIT", "12000"))


@dataclass
class ArticleData:
    url: str
    title: str
    source: str
    published_ts: int | None = None
    author: str | None = None
    description: str | None = None
    text: str = ""


_CACHE_LOCK = Lock()
_CACHE: dict[str, dict[str, object]] = {}


def _domain_from_url(url: str) -> str:
    try:
        return urlparse(url).netloc
    except Exception:
        return ""


def _clean_text(chunks: list[str]) -> str:
    cleaned = []
    for chunk in chunks:
        txt = " ".join(chunk.split())
        if len(txt) < 40:
            continue
        cleaned.append(txt)
    text = "\n\n".join(cleaned)
    if len(text) > ARTICLE_TEXT_LIMIT:
        return text[:ARTICLE_TEXT_LIMIT]
    return text


def _clean_snippet(snippet: str) -> str:
    if not snippet:
        return ""
    return BeautifulSoup(snippet, "html.parser").get_text(" ", strip=True)


def _normalize_summary_hint(summary_hint: str | None) -> str:
    if not summary_hint:
        return ""
    raw = summary_hint.strip()
    if not raw:
        return ""
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, dict):
            for key in ("summary", "content", "description", "text", "body"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return _clean_snippet(val)
        if isinstance(data, list):
            parts = [str(p) for p in data if isinstance(p, (str, int, float))]
            if parts:
                return _clean_snippet(" ".join(parts))
    return _clean_snippet(raw)


def _extract_investing_text(soup: BeautifulSoup) -> str:
    selectors = [
        "div.articlePage",
        "div.articlePage__content",
        "div.WYSIWYG",
        "div#article",
        "div.articleContainer",
        "div.article__content",
        "div.contentSectionDetails",
    ]
    for selector in selectors:
        node = soup.select_one(selector)
        if node:
            paragraphs = [p.get_text(" ", strip=True)
                          for p in node.find_all("p")]
            text = _clean_text(paragraphs)
            if text:
                return text
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.get_text(strip=True))
        except Exception:
            continue
        if isinstance(data, dict):
            body = data.get("articleBody")
            if body:
                return _clean_text([str(body)])
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict) and entry.get("articleBody"):
                    return _clean_text([str(entry.get("articleBody"))])
    return ""


def _extract_article_html(html: str, *, domain: str = "") -> tuple[str, str | None, str | None, str]:
    soup = BeautifulSoup(html, "html.parser")

    title = ""
    title_tag = soup.find("meta", property="og:title")
    if title_tag and title_tag.get("content"):
        title = title_tag["content"].strip()
    if not title and soup.title and soup.title.get_text():
        title = soup.title.get_text(" ", strip=True)
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text(" ", strip=True)

    desc = None
    desc_tag = soup.find("meta", attrs={"name": "description"})
    if desc_tag and desc_tag.get("content"):
        desc = desc_tag["content"].strip()
    og_desc = soup.find("meta", property="og:description")
    if og_desc and og_desc.get("content"):
        desc = og_desc["content"].strip()

    author = None
    author_tag = soup.find("meta", attrs={"name": "author"})
    if author_tag and author_tag.get("content"):
        author = author_tag["content"].strip()

    text = ""
    if "investing.com" in domain:
        text = _extract_investing_text(soup)
    if not text:
        article = soup.find("article")
        if article:
            paragraphs = [p.get_text(" ", strip=True)
                          for p in article.find_all("p")]
        else:
            main = soup.find("main") or soup.find(
                "div", attrs={"role": "main"})
            container = main if main else soup.body
            paragraphs = [p.get_text(" ", strip=True)
                          for p in (container or soup).find_all("p")]
        text = _clean_text(paragraphs)
    return title, desc, author, text


def fetch_article(url: str) -> ArticleData:
    domain = _domain_from_url(url).lower()
    headers = INVESTING_HEADERS if "investing.com" in domain else HEADERS
    r = requests.get(url, headers=headers, timeout=20)
    r.raise_for_status()

    title, desc, author, text = _extract_article_html(r.text, domain=domain)
    source = domain or "unknown"

    return ArticleData(
        url=url,
        title=title or "",
        source=source,
        description=desc,
        author=author,
        text=text,
    )


def _cache_get(url: str) -> dict[str, object] | None:
    with _CACHE_LOCK:
        entry = _CACHE.get(url)
        if not entry:
            return None
        if int(time.time()) - int(entry.get("ts", 0)) > ARTICLE_CACHE_TTL:
            _CACHE.pop(url, None)
            return None
        return dict(entry)


def _cache_set(url: str, payload: dict[str, object]) -> None:
    with _CACHE_LOCK:
        _CACHE[url] = {"ts": int(time.time()), **payload}


def enrich_article(
    url: str,
    title_hint: str | None = None,
    source_hint: str | None = None,
    summary_hint: str | None = None,
    refresh: bool = False,
) -> dict[str, object]:
    if not refresh:
        cached = _cache_get(url)
        if cached:
            return cached

    scrape_error = None
    try:
        article = fetch_article(url)
    except Exception as exc:
        scrape_error = str(exc)
        article = ArticleData(
            url=url,
            title=title_hint or "",
            source=source_hint or _domain_from_url(url) or "unknown",
            text="",
        )

    title = title_hint or article.title
    source = source_hint or article.source

    summary_clean = _normalize_summary_hint(summary_hint)

    # Prefer full scraped article text; fall back to the RSS/preview summary if scraping fails.
    text_for_ai = article.text or summary_clean
    text_source = "article" if article.text else ("feed_summary" if summary_clean else "none")

    if not text_for_ai:
        summary = {"error": "No article text extracted."}
    else:
        try:
            summary = summarize_and_translate(title=title, source=source, text=text_for_ai)
        except GeminiError as exc:
            summary = {"error": str(exc)}
        except Exception as exc:
            summary = {"error": f"Failed to summarize: {exc}"}

    display_text = article.text
    excerpt = display_text[:] if display_text else ""

    payload = {
        "article": {
            "url": article.url,
            "title": title,
            "source": source,
            "author": article.author,
            "description": article.description,
            "text_excerpt": excerpt,
            "text_length": len(article.text),
            "text_source": text_source,
            "scrape_error": scrape_error,
            "text": display_text,
        },
        "summary": summary,
        "feed_summary": summary_clean,
    }

    _cache_set(url, payload)
    return payload
