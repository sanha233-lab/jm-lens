"""Reverse web text search for rare OCR dialogue lines, proper nouns, and scanlator tags."""

from __future__ import annotations

import re
import time
from urllib.parse import quote_plus, urlparse

from curl_cffi.requests import AsyncSession
from pyquery import PyQuery as pq

from app.config import AppConfig
from app.engines.bing import _decode_bing_redirect_url, _is_bing_noise
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit
from app.engines.ocr import FILLER_PHRASES, UI_BOILERPLATE_RE
from app.jm.client import ensure_ascii_ca_bundle
from app.jm.clue_extractor import (
    CJK_RE,
    JAPANESE_KANA_RE,
    SERP_FURNITURE_RE,
    WEB_PUBLISHER_NOISE_RE,
    _NAV_FRAGMENT_RE,
    normalize_unicode,
    to_simplified,
)

_SCANLATOR_TAG_RE = re.compile(
    r"[\[\【][^\]\】]{2,32}(?:汉化|漢化|翻譯|翻译|COMIC|コミック|個人|个人)[^\]\】]*[\]\】]",
    re.I,
)
_KATAKANA_NOUN_RE = re.compile(r"[\u30a0-\u30ff\u30fc]{3,}")
_COMIC_DOMAINS = (
    "e-hentai",
    "exhentai",
    "nhentai",
    "hitomi",
    "jmcomic",
    "18comic",
    "wnacg",
    "dlsite",
    "fanza",
    "pixiv",
    "melonbooks",
    "booth",
    "toranoana",
    "hentai",
    "doujin",
    "manga",
    "comic",
    "ehviewer",
)
_COMIC_TITLE_MARKER_RE = re.compile(
    r"(?:汉化|漢化|同人|漫画|漫畫|本子|単行本|單行本|COMIC|DL版|無修正|无修正|第\s*\d+\s*[話话巻卷])",
    re.I,
)


def select_rare_dialogue_queries(engine_results: list[EngineResult], max_queries: int = 2) -> list[str]:
    """Select up to `max_queries` distinctive OCR dialogue/scanlator lines for web text lookup."""
    if max_queries <= 0:
        return []

    raw_candidates: list[str] = []
    for er in engine_results:
        if er.engine != "ocr" or er.status != "ok":
            continue
        for h in er.hits:
            raw_t = str((h.extra or {}).get("raw_text") or "").strip()
            if raw_t:
                raw_candidates.append(raw_t)
            if h.title:
                raw_candidates.append(h.title)

    scored: list[tuple[int, int, str]] = []
    for raw in raw_candidates:
        s = normalize_unicode(raw).strip(":：-–—.,!?~·•「」『』 ")
        if len(s) < 4 or len(s) > 48:
            continue
        if UI_BOILERPLATE_RE.search(s) or SERP_FURNITURE_RE.search(s) or _NAV_FRAGMENT_RE.match(s):
            continue

        content_probe = s
        for filler in FILLER_PHRASES:
            content_probe = content_probe.replace(filler, "")
        cjk_kana_cnt = len(CJK_RE.findall(content_probe)) + len(JAPANESE_KANA_RE.findall(content_probe))
        if cjk_kana_cnt < 4:
            continue

        score = 0
        if _SCANLATOR_TAG_RE.search(s):
            score += 5
        if _KATAKANA_NOUN_RE.search(s):
            score += 4
        if 6 <= len(s) <= 22:
            score += 3
        elif 4 <= len(s) <= 32:
            score += 1
        if cjk_kana_cnt >= 6:
            score += 2
        scored.append((score, -len(s), s))

    scored.sort(key=lambda item: (-item[0], -item[1]))

    selected: list[str] = []
    kept_norms: list[str] = []
    for _, _, phrase in scored:
        nk = to_simplified(phrase).casefold()
        if not nk:
            continue
        if any(nk == k or nk in k or k in nk for k in kept_norms):
            continue
        kept_norms.append(nk)
        selected.append(phrase)
        if len(selected) >= max_queries:
            break

    return selected


def _is_comic_relevant_web_result(title: str, url: str) -> bool:
    clean_t = (title or "").strip()
    if not clean_t or _is_bing_noise(clean_t, url):
        return False
    if WEB_PUBLISHER_NOISE_RE.search(f"{clean_t} {url}") or SERP_FURNITURE_RE.search(clean_t):
        return False
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if any(dom in host for dom in _COMIC_DOMAINS):
        return True
    if _COMIC_TITLE_MARKER_RE.search(clean_t):
        return True
    return False


def parse_bing_web_results(html: str, limit: int = 6) -> list[UpstreamHit]:
    """Extract comic/doujin-relevant hits from Bing web SERP HTML."""
    if not html:
        return []
    doc = pq(html)
    hits: list[UpstreamHit] = []
    seen: set[tuple[str, str]] = set()
    for li in doc("li.b_algo").items():
        a = li.find("h2 a")
        title = re.sub(r"\s+", " ", a.text() or "").strip()
        href = _decode_bing_redirect_url((a.attr("href") or "").strip())
        if not _is_comic_relevant_web_result(title, href):
            continue
        key = (title.casefold(), href)
        if key in seen:
            continue
        seen.add(key)
        host = (urlparse(href).hostname or "").replace("www.", "") if href else "Bing"
        hits.append(
            UpstreamHit(
                engine="bing",
                title=title,
                similarity=76.0,
                url=href,
                source_site=f"{host or 'Bing'} · 台词反查",
                extra={"dialogue_web": True},
            )
        )
        if len(hits) >= limit:
            break
    return hits


async def search_dialogue_web(phrases: list[str], cfg: AppConfig) -> EngineResult:
    """Query Bing web search with rare OCR dialogue phrases and return comic-relevant hits."""
    start = time.perf_counter()
    clean_phrases = [p.strip() for p in phrases if p and p.strip()][:2]
    if not clean_phrases:
        return EngineResult(engine="bing", status="empty", elapsed_ms=0, hits=[])

    proxy = cfg.resolve_proxy()
    timeout = min(12, max(6, int(cfg.request_timeout)))
    ca_bundle = ensure_ascii_ca_bundle()

    all_hits: list[UpstreamHit] = []
    seen: set[tuple[str, str]] = set()
    last_url = ""
    last_err: Exception | None = None

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            verify=ca_bundle,
            timeout=timeout,
        ) as session:
            for phrase in clean_phrases:
                q = f'"{phrase}" 漫画 OR 同人 OR 汉化 OR e-hentai'
                search_url = f"https://www.bing.com/search?q={quote_plus(q)}"
                last_url = search_url
                try:
                    resp = await session.get(search_url)
                    for hit in parse_bing_web_results(resp.text, limit=6):
                        key = (hit.title.casefold(), hit.url)
                        if key not in seen:
                            seen.add(key)
                            all_hits.append(hit)
                except Exception as exc:
                    last_err = exc
    except Exception as exc:
        last_err = exc

    elapsed = int((time.perf_counter() - start) * 1000)
    if all_hits:
        return EngineResult(
            engine="bing",
            status="ok",
            elapsed_ms=elapsed,
            hits=all_hits[:8],
            search_url=last_url,
        )
    if last_err is not None:
        msg, hint = classify_engine_error("Bing 台词反查", last_err)
        return EngineResult(
            engine="bing",
            status="error",
            elapsed_ms=elapsed,
            error_message=msg,
            hint=hint,
        )
    return EngineResult(engine="bing", status="empty", elapsed_ms=elapsed, hits=[], search_url=last_url)
