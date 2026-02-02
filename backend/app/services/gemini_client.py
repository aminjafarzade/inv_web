import json
import os
import re
from typing import Any

import requests

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-1.5-flash").strip()
GEMINI_TIMEOUT = int(os.getenv("GEMINI_TIMEOUT", "30"))


class GeminiError(RuntimeError):
    pass


def _sanitize_jsonish(text: str) -> str:
    """Best-effort cleanup for model outputs that *intend* to be JSON."""
    if not text:
        return ""

    cleaned = text
    # Normalize unicode line separators and smart quotes.
    cleaned = cleaned.replace("\u2028", "\n").replace("\u2029", "\n")
    cleaned = (
        cleaned.replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )
    # Collapse whitespace so JSON isn't split across lines/tabs.
    cleaned = re.sub(r"[\r\n\t]+", " ", cleaned)
    # Drop trailing commas that sometimes appear in model outputs.
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return cleaned.strip()


def _normalize_block(block: Any) -> dict[str, str]:
    if isinstance(block, dict):
        summary = str(block.get("summary") or "").strip()
        expectation = str(block.get("expectation") or "").strip()
        return {
            "summary": summary or "Not specified",
            "expectation": expectation or "Not specified",
        }
    if isinstance(block, str):
        text = block.strip()
        return {
            "summary": text or "Not specified",
            "expectation": "Not specified",
        }
    return {"summary": "Not specified", "expectation": "Not specified"}


def _normalize_output(parsed: dict[str, Any] | None, fallback_text: str) -> dict[str, Any]:
    if not parsed:
        # If the model output *looks like* JSON but is malformed/truncated, don't
        # pass it through to the UI as the English summary.
        fb = (fallback_text or "").strip()
        looks_jsonish = fb.startswith("{") and ("\"en\"" in fb or "\"ru\"" in fb or "\"az\"" in fb)
        safe_fallback = "" if looks_jsonish else fb
        return {
            "en": {"summary": safe_fallback or "Not specified", "expectation": "Not specified"},
            "ru": {"summary": "", "expectation": "Not specified"},
            "az": {"summary": "", "expectation": "Not specified"},
        }

    # Support older shape (summary_en / summary_az, etc.)
    if any(k.startswith("summary_") for k in parsed.keys()):
        return {
            "en": {
                "summary": str(parsed.get("summary_en") or "").strip() or "Not specified",
                "expectation": str(parsed.get("expectation_en") or "Not specified").strip(),
            },
            "ru": {
                "summary": str(parsed.get("summary_ru") or "").strip(),
                "expectation": str(parsed.get("expectation_ru") or "Not specified").strip(),
            },
            "az": {
                "summary": str(parsed.get("summary_az") or "").strip(),
                "expectation": str(parsed.get("expectation_az") or "Not specified").strip(),
            },
        }

    return {
        "en": _normalize_block(parsed.get("en")),
        "ru": _normalize_block(parsed.get("ru")),
        "az": _normalize_block(parsed.get("az")),
    }


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9]*\n?", "", cleaned)
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
    return cleaned.strip()


def _extract_json(text: str) -> dict[str, Any] | None:
    """Extract the first JSON object from the model output.

    Handles:
    - code fences
    - extra text before/after JSON
    - JSON spread across lines
    - some minor "json-ish" issues
    """
    if not text:
        return None

    cleaned = _sanitize_jsonish(_strip_code_fences(text))
    if not cleaned:
        return None

    decoder = json.JSONDecoder()

    # 1) Direct parse.
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass

    # 2) Parse from first '{' with raw_decode (tolerates trailing text).
    start = cleaned.find("{")
    if start == -1:
        return None
    try:
        obj, _end = decoder.raw_decode(cleaned[start:])
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass

    # 3) Balanced-brace fallback.
    depth = 0
    end = None
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end is None:
        return None

    candidate = cleaned[start:end]
    try:
        obj = json.loads(candidate)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _call_gemini(prompt: str, *, use_json_mime: bool) -> tuple[str, str | None]:
    """Call Gemini and return (text_out, finish_reason)."""
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
        f"?key={GEMINI_API_KEY}"
    )

    generation_config: dict[str, Any] = {
        "temperature": 0.2,
        "maxOutputTokens": int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "2048")),
    }

    # Ask the API to return JSON when supported.
    if use_json_mime:
        generation_config["responseMimeType"] = "application/json"

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": generation_config,
    }

    resp = requests.post(url, json=payload, timeout=GEMINI_TIMEOUT)
    if resp.status_code != 200:
        raise GeminiError(f"Gemini request failed: {resp.status_code} {resp.text[:200]}")

    data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        raise GeminiError("Gemini returned no candidates")

    cand0 = candidates[0]
    parts = cand0.get("content", {}).get("parts", [])
    text_out = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
    finish_reason = cand0.get("finishReason")
    return text_out, finish_reason


def summarize_and_translate(
    *,
    title: str,
    source: str,
    text: str,
) -> dict[str, Any]:
    if not GEMINI_API_KEY:
        raise GeminiError("Missing GEMINI_API_KEY")

    text = (text or "").strip()
    if not text:
        return _normalize_output(None, "")

    max_chars = int(os.getenv("GEMINI_MAX_INPUT_CHARS", "12000"))
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars]

    prompt = (
        "You are a financial news assistant. Summarize the article and provide a short expectation/outlook.\n"
        "Return ONLY valid JSON with this shape, on a SINGLE LINE (no line breaks):\n"
        "{"
        "\"en\":{\"summary\":\"...\",\"expectation\":\"...\"},"
        "\"ru\":{\"summary\":\"...\",\"expectation\":\"...\"},"
        "\"az\":{\"summary\":\"...\",\"expectation\":\"...\"}"
        "}\n"
        "Rules:\n"
        "- Summary: 2-3 sentences max.\n"
        "- Expectation: 1-2 sentences. If not stated, write \"Not specified\".\n"
        "- Translate the English summary and expectation into Russian and Azerbaijani.\n"
        "- No markdown, no extra keys, no extra text.\n\n"
        f"Title: {title}\n"
        f"Source: {source}\n"
        "Article:\n"
        f"{text}\n"
    )

    # Try structured JSON output first, then fall back to plain text parsing.
    for attempt in ("json", "plain"):
        use_json_mime = attempt == "json"
        try:
            text_out, _finish = _call_gemini(prompt, use_json_mime=use_json_mime)
        except GeminiError as exc:
            # If the API doesn't support responseMimeType for this model/endpoint,
            # retry without it.
            if use_json_mime and ("Unknown name" in str(exc) or "responseMimeType" in str(exc)):
                continue
            raise

        parsed = _extract_json(text_out)
        if parsed:
            return _normalize_output(parsed, "")

        # If we got something but couldn't parse, loop and try the fallback mode.
        last_text = text_out.strip()

    # Final fallback: do NOT leak malformed JSON into the UI.
    return _normalize_output(None, last_text if "last_text" in locals() else "")
