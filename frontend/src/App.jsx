import { useEffect, useMemo, useState } from "react";

const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";
const DEFAULT_LIMIT = 200;

const SOURCE_LABELS = {
  bloomberg: "Bloomberg",
  investing: "Investing.com",
  investing_earnings: "Investing Earnings",
  seekingalpha_transcripts: "Seeking Alpha Transcripts",
  seekingalpha_news: "Seeking Alpha News",
  yahoo_topstories: "Yahoo Top Stories",
  yahoo_finance: "Yahoo Finance",
  oninvest: "OnInvest",
};

const formatDate = (ts) => {
  if (!ts) return "";
  const dt = new Date(ts * 1000);
  return dt.toLocaleString(undefined, {
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
};

const timeAgo = (ts) => {
  if (!ts) return "";
  const diff = Math.max(0, Date.now() - ts * 1000);
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
};

export default function App() {
  const [items, setItems] = useState([]);
  const [sources, setSources] = useState([]);
  const [errors, setErrors] = useState({});
  const [status, setStatus] = useState("idle");
  const [search, setSearch] = useState("");
  const [activeSource, setActiveSource] = useState("all");
  const [lastUpdated, setLastUpdated] = useState(null);
  const [activeItem, setActiveItem] = useState(null);
  const [detailStatus, setDetailStatus] = useState("idle");
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState(null);
  const [detailLang, setDetailLang] = useState("en");

  const loadNews = async ({ refresh = false } = {}) => {
    try {
      setStatus("loading");
      const params = new URLSearchParams();
      params.set("limit", String(DEFAULT_LIMIT));
      if (activeSource !== "all") {
        params.set("sources", activeSource);
      }
      if (refresh) {
        params.set("refresh", "true");
      }
      const res = await fetch(`${API_URL}/api/news?${params.toString()}`);
      if (!res.ok) {
        throw new Error(`Request failed: ${res.status}`);
      }
      const data = await res.json();
      setItems(Array.isArray(data.items) ? data.items : []);
      setSources(Array.isArray(data.sources) ? data.sources : []);
      setErrors(data.errors || {});
      setLastUpdated(data.generated_ts ? new Date(data.generated_ts * 1000) : new Date());
      setStatus("ready");
    } catch (err) {
      setStatus("error");
      setErrors({ general: err.message || "Failed to load news." });
    }
  };

  useEffect(() => {
    loadNews();
  }, [activeSource]);

  const openDetails = async (item) => {
    setActiveItem(item);
    setDetailLang("en");
    setDetailStatus("loading");
    setDetail(null);
    setDetailError(null);
    try {
      const res = await fetch(`${API_URL}/api/news/details`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: item.url,
          title: item.title,
          source: item.source,
          summary: item.summary,
          // During development, bypass backend cache so fixes show up immediately.
          refresh: true,
        }),
      });
      if (!res.ok) {
        throw new Error(`Details request failed: ${res.status}`);
      }
      const data = await res.json();
      setDetail(data);
      setDetailStatus("ready");
    } catch (err) {
      setDetailError(err.message || "Failed to load details.");
      setDetailStatus("error");
    }
  };

  const closeDetails = () => {
    setActiveItem(null);
    setDetail(null);
    setDetailStatus("idle");
    setDetailError(null);
  };

  const truncateText = (text, limit = 180) => {
    if (!text) return "";
    const cleaned = text.trim();
    if (cleaned.length <= limit) return cleaned;
    const slice = cleaned.slice(0, limit);
    const lastSpace = slice.lastIndexOf(" ");
    return `${slice.slice(0, lastSpace > 60 ? lastSpace : limit)}…`;
  };

  const normalizeSummary = (summary) => {
    if (!summary) return null;
    if (typeof summary === "string") {
      const trimmed = summary.trim();
      if (!trimmed) return null;
      if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
        try {
          return JSON.parse(trimmed);
        } catch (err) {
          const match = trimmed.match(/\{.*\}/s);
          if (match) {
            try {
              return JSON.parse(match[0]);
            } catch (innerErr) {
              return null;
            }
          }
          return null;
        }
      }
      return { en: { summary: trimmed, expectation: "" } };
    }
    if (typeof summary === "object") {
      // Sometimes the backend may return { en: { summary: "{...json...}" ... }, ... }
      // (i.e., the model output got stuffed into en.summary as a string). Detect and
      // recover by parsing that inner JSON. If parsing fails (truncated JSON), return
      // null so the UI falls back to the RSS summary instead of showing a JSON blob.
      const inner = summary?.en?.summary;
      if (typeof inner === "string") {
        const t = inner.trim();
        if (t.startsWith("{") || t.startsWith("[")) {
          try {
            const parsed = JSON.parse(t);
            if (parsed && typeof parsed === "object") return parsed;
          } catch (err) {
            const match = t.match(/\{.*\}/s);
            if (match) {
              try {
                const parsed = JSON.parse(match[0]);
                if (parsed && typeof parsed === "object") return parsed;
              } catch (innerErr) {
                return null;
              }
            }
            return null;
          }
        }
      }
      return summary;
    }
    return null;
  };

  const getLangBlock = (summary, lang) => {
    if (!summary || typeof summary !== "object") {
      return { summary: "", expectation: "" };
    }
    const direct = summary[lang];
    if (direct && typeof direct === "object") {
      return {
        summary: direct.summary || "",
        expectation: direct.expectation || "",
      };
    }
    if (lang === "en" && summary.summary_en) {
      return { summary: summary.summary_en, expectation: summary.expectation_en || "" };
    }
    if (lang === "ru" && summary.summary_ru) {
      return { summary: summary.summary_ru, expectation: summary.expectation_ru || "" };
    }
    if (lang === "az" && summary.summary_az) {
      return { summary: summary.summary_az, expectation: summary.expectation_az || "" };
    }
    return { summary: "", expectation: "" };
  };

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    if (!query) return items;
    return items.filter((item) => {
      const haystack = [item.title, item.summary, item.source, (item.tickers || []).join(" ")]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return haystack.includes(query);
    });
  }, [items, search]);

  const sourceOptions = ["all", ...sources];
  const hasErrors = Object.keys(errors || {}).length > 0;
  const normalizedSummary = useMemo(() => normalizeSummary(detail?.summary), [detail]);
  const summaryError = normalizedSummary && normalizedSummary.error ? normalizedSummary.error : null;
  const langBlock = normalizedSummary
    ? getLangBlock(normalizedSummary, detailLang)
    : { summary: "", expectation: "" };
  const fallbackSummary = detail ? detail.feed_summary || activeItem?.summary || "" : "";
  const summaryText =
    langBlock.summary || (detailLang === "en" ? fallbackSummary : "Translation unavailable.");
  const expectationText =
    langBlock.expectation || (detailLang === "en" ? "Not specified" : "Translation unavailable.");

  return (
    <div className="app">
      <header className="hero">
        <div>
          <p className="overline">Live Market Pulse</p>
          <h1>Investor News Desk</h1>
          <p className="subtitle">
            A focused, multi-source feed for market movers, earnings chatter, and macro headlines.
          </p>
        </div>
        <div className="hero-panel">
          <div className="metric">
            <span className="metric-label">Stories</span>
            <span className="metric-value">{items.length}</span>
          </div>
          <div className="metric">
            <span className="metric-label">Filtered</span>
            <span className="metric-value">{filtered.length}</span>
          </div>
          <div className="metric">
            <span className="metric-label">Updated</span>
            <span className="metric-value">{lastUpdated ? timeAgo(lastUpdated.getTime() / 1000) : "--"}</span>
          </div>
        </div>
      </header>

      <section className="controls">
        <div className="control">
          <label htmlFor="source">Source</label>
          <select
            id="source"
            value={activeSource}
            onChange={(event) => setActiveSource(event.target.value)}
          >
            {sourceOptions.map((source) => (
              <option key={source} value={source}>
                {source === "all" ? "All Sources" : SOURCE_LABELS[source] || source}
              </option>
            ))}
          </select>
        </div>
        <div className="control search">
          <label htmlFor="search">Search</label>
          <input
            id="search"
            placeholder="Tickers, headlines, keywords..."
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <button className="refresh" onClick={() => loadNews({ refresh: true })}>
          Refresh Feed
        </button>
      </section>

      {hasErrors && (
        <section className="errors">
          {Object.entries(errors).map(([key, message]) => (
            <p key={key}>
              <strong>{key}</strong>: {message}
            </p>
          ))}
        </section>
      )}

      <section className="feed">
        {status === "loading" && (
          <div className="loading-grid">
            {Array.from({ length: 6 }).map((_, idx) => (
              <div key={idx} className="skeleton" />
            ))}
          </div>
        )}
        {status !== "loading" && filtered.length === 0 && (
          <div className="empty">No stories match that search yet.</div>
        )}
        {status !== "loading" && filtered.length > 0 && (
          <div className="cards">
            {filtered.map((item, idx) => (
              <article className="news-card" key={item.id} style={{ "--i": idx }}>
                <div className="news-meta">
                  <span className="badge">{SOURCE_LABELS[item.source] || item.source}</span>
                  <span className="time">{formatDate(item.published_ts)}</span>
                </div>
                <h2>
                  <button className="title-button" onClick={() => openDetails(item)}>
                    {item.title}
                  </button>
                </h2>
                {item.summary && <p className="summary">{truncateText(item.summary)}</p>}
                {item.tickers && item.tickers.length > 0 && (
                  <div className="tickers">
                    {item.tickers.slice(0, 6).map((ticker) => (
                      <span key={ticker} className="ticker">
                        {ticker}
                      </span>
                    ))}
                  </div>
                )}
              </article>
            ))}
          </div>
        )}
      </section>

      {activeItem && (
        <div className="modal-backdrop" onClick={closeDetails}>
          <div className="modal" onClick={(event) => event.stopPropagation()}>
            <div className="modal-header">
              <div>
                <p className="modal-source">{SOURCE_LABELS[activeItem.source] || activeItem.source}</p>
                <h3>{activeItem.title}</h3>
              </div>
              <button className="close" onClick={closeDetails}>
                Close
              </button>
            </div>

            <div className="modal-meta">
              <span>{formatDate(activeItem.published_ts)}</span>
              <a href={activeItem.url} target="_blank" rel="noreferrer">
                Open original
              </a>
            </div>

            {detailStatus === "loading" && <div className="modal-loading">Loading summary…</div>}
            {detailStatus === "error" && <div className="modal-error">{detailError}</div>}

            {detailStatus === "ready" && detail && (
              <div className="modal-body">
                <div className="lang-tabs">
                  <button
                    className={detailLang === "en" ? "tab active" : "tab"}
                    onClick={() => setDetailLang("en")}
                  >
                    English
                  </button>
                  <button
                    className={detailLang === "az" ? "tab active" : "tab"}
                    onClick={() => setDetailLang("az")}
                  >
                    Azərbaycan
                  </button>
                  <button
                    className={detailLang === "ru" ? "tab active" : "tab"}
                    onClick={() => setDetailLang("ru")}
                  >
                    Русский
                  </button>
                </div>

                {detail.article?.text_source === "feed_summary" && (
                  <div className="modal-note">Using the RSS summary because the full article could not be fetched.</div>
                )}
                {!langBlock.summary && detailLang === "en" && fallbackSummary && (
                  <div className="modal-note">Showing the RSS summary.</div>
                )}
                {!langBlock.summary && detailLang !== "en" && (
                  <div className="modal-note">Translation unavailable for this article.</div>
                )}
                {summaryError && (
                  <div className="modal-error">{summaryError}</div>
                )}

                {summaryText && (
                  <div className="detail-block">
                    <h4>Summary</h4>
                    <p className="article-text">{summaryText}</p>
                  </div>
                )}

                {detail.article?.text && (
                  <details className="article-details">
                    <summary>Article text</summary>
                    <p className="article-text">{detail.article.text}</p>
                  </details>
                )}

                <div className="detail-block expectation-block">
                  <h4>Expectation</h4>
                  <p>{expectationText}</p>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
