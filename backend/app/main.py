import os

from dotenv import load_dotenv

from fastapi import FastAPI, Query
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware

from .services.article_enricher import enrich_article
from .services.news_sources import get_news_payload

load_dotenv()

app = FastAPI(title="Investor News API", version="0.1.0")

cors_origins = os.getenv("CORS_ORIGINS", "*")
if cors_origins.strip() == "*":
    allow_origins = ["*"]
else:
    allow_origins = [o.strip() for o in cors_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/news")
def news(
    sources: str | None = Query(default=None, description="Comma-separated source ids"),
    limit: int = Query(default=200, ge=1, le=500),
    refresh: bool = Query(default=False, description="Force refresh, bypass cache"),
) -> dict[str, object]:
    return get_news_payload(sources=sources, limit=limit, refresh=refresh)


class NewsDetailRequest(BaseModel):
    url: str
    title: str | None = None
    source: str | None = None
    summary: str | None = None
    refresh: bool = False


@app.post("/api/news/details")
def news_details(payload: NewsDetailRequest) -> dict[str, object]:
    return enrich_article(
        payload.url,
        title_hint=payload.title,
        source_hint=payload.source,
        summary_hint=payload.summary,
        refresh=payload.refresh,
    )
