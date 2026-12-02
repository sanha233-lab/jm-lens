"""Bing Visual Search adapter using curl_cffi multipart upload and SERP parsing."""

from __future__ import annotations

import base64
import re
import time
from urllib.parse import parse_qs, unquote_plus, urlparse

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from pyquery import PyQuery as pq

from app.config import AppConfig
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit
from app.jm.client import ensure_ascii_ca_bundle

BING_NOISE_DOMAINS = (
    "bing.com",
    "microsoft.com",
    "support.microsoft.com",
    "explore.microsoft.com",
    "learn.microsoft.com",
    "chromewebstore.google.com",
    "addons.mozilla.org",
    "visualstudio.com",
    "psytoolkit.org",
    "wikipedia.org",
    "assets.clip-studio.com",
    "nhk.or.jp",
)

BING_GENERIC_TITLES = (
    "bing visual search",
    "free visual search tool",
    "search images - bing",
    "bing images",
    "search - microsoft bing",
    "visualsearch",
    "visual studio code",
    "視覚探索",
    "視覺探索",
    "视觉探索",
    "探し物を見つける",
    "作品検索",
    "bingビジュアル検索",
    "ビジュアル検索ガイド",
    "nhk world",
    "nhkワールド",
    "easy japanese",
    "やさしい日本語",
    "ビジュアル検索",
    "無料・試し読み漫画",
    "japanese manga comic panels",
    "face sitting art style",
    "认真你就输啦",
    "老司机漫画",
    "日本語学習におすすめ",
    "japanese vocabulary (kotoba)",
    "大鸟可不敢乱转",
    "大鳥可不敢亂轉",
)


def _decode_bing_redirect_url(raw_url: str) -> str:
    """Resolve Bing /ck/a?...&u=a1<b64> tracking links back to target URLs when present."""
    if not raw_url:
        return ""
    if "bing.com/ck/a" not in raw_url:
        return raw_url
    try:
        qs = parse_qs(urlparse(raw_url).query)
        u_vals = qs.get("u") or []
        if u_vals and u_vals[0].startswith("a1"):
            payload = u_vals[0][2:]
            payload += "=" * (-len(payload) % 4)
            decoded = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", errors="ignore")
            if decoded.startswith(("http://", "https://")):
                return decoded
    except Exception:
        pass
    return raw_url


def _is_bing_noise(title: str, url: str) -> bool:
    low_t = (title or "").strip().lower()
    if not low_t or any(g in low_t for g in BING_GENERIC_TITLES):
        return True
    try:
        host = (urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in BING_NOISE_DOMAINS):
            return True
    except Exception:
        pass
    return False


async def search_bing(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Upload image bytes to Bing Visual Search and parse entity + SERP hits."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()
    timeout = min(20, max(8, cfg.request_timeout))
    ca_bundle = ensure_ascii_ca_bundle()

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            verify=ca_bundle,
            timeout=timeout,
        ) as session:
            mp = CurlMime()
            mp.addpart(name="cbir", data=b"sbi")
            mp.addpart(name="imageBin", data=base64.b64encode(image_bytes))
            resp = await session.post(
                "https://www.bing.com/images/search?view=detailv2&iss=sbiupload&FORM=SBIHMP",
                multipart=mp,
                cookies={"SRCHHPGUSR": "ADLT=OFF"},
                headers={"Referer": "https://www.bing.com/images/feed"},
            )

        final_url = str(resp.url)
        hits: list[UpstreamHit] = []
        seen_titles: set[str] = set()

        # 1. Representative query detected by Bing Visual Search in final redirect URL
        qs = parse_qs(urlparse(final_url).query)
        rep_q = (qs.get("q") or [""])[0].strip()
        if rep_q and not _is_bing_noise(rep_q, "https://example.invalid"):
            clean_rep = unquote_plus(rep_q).strip()
            if clean_rep and clean_rep.casefold() not in seen_titles:
                seen_titles.add(clean_rep.casefold())
                hits.append(
                    UpstreamHit(
                        engine="bing",
                        title=clean_rep,
                        similarity=88.0,
                        url=final_url,
                        source_site="Bing 视觉实体识别",
                    )
                )

        # 2. Parse embedded non-noise SERP results
        doc = pq(resp.text)
        for li in doc("li.b_algo").items():
            a = li.find("h2 a")
            title = re.sub(r"\s+", " ", a.text() or "").strip()
            href = _decode_bing_redirect_url((a.attr("href") or "").strip())
            if not title or _is_bing_noise(title, href):
                continue
            if title.casefold() in seen_titles:
                continue
            seen_titles.add(title.casefold())
            host = (urlparse(href).hostname or "").replace("www.", "") if href else "Bing"
            hits.append(
                UpstreamHit(
                    engine="bing",
                    title=title,
                    similarity=74.0,
                    url=href,
                    source_site=host or "Bing",
                )
            )
            if len(hits) >= 15:
                break

        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="bing",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
            search_url=final_url,
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        msg, hint = classify_engine_error("Bing", exc)
        return EngineResult(
            engine="bing",
            status="error",
            elapsed_ms=elapsed,
            error_message=msg,
            hint=hint,
        )
