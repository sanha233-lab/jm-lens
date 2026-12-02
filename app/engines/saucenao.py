"""SauceNAO reverse image search adapter (API Key mode + anonymous Web HTML fallback)."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urljoin

import httpx
from pyquery import PyQuery as pq

from app.config import AppConfig
from app.engines.common import (
    classify_engine_error,
    ensure_list_str,
    parse_bracket_author_circle,
)
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import DEFAULT_USER_AGENT

SAUCENAO_BASE = "https://saucenao.com"
SIM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _parse_web_result_block(res_pq: pq) -> UpstreamHit | None:
    sim_text = res_pq.find(".resultsimilarityinfo").text().strip()
    m_sim = SIM_RE.search(sim_text)
    if not m_sim:
        return None
    similarity = round(float(m_sim.group(1)), 1)

    title_raw = res_pq.find(".resulttitle").text().strip()
    title_lines = [line.strip() for line in title_raw.splitlines() if line.strip()]
    content_raw = res_pq.find(".resultcontentcolumn").text().strip()
    content_lines = [line.strip() for line in content_raw.splitlines() if line.strip()]

    author = ""
    circle = ""
    material = ""
    characters = ""

    remaining_title_lines: list[str] = []
    for line in title_lines:
        low = line.lower()
        if low.startswith(("member:", "author(s):", "author:", "artist(s):", "artist:", "creator(s):", "creator:")):
            val = line.split(":", 1)[1].strip()
            if val and not author:
                author = val
        else:
            remaining_title_lines.append(line)

    title = remaining_title_lines[0] if remaining_title_lines else ""
    title_jp = remaining_title_lines[1] if len(remaining_title_lines) > 1 else ""

    for line in content_lines:
        low = line.lower()
        if low.startswith(("member:", "author(s):", "author:", "artist(s):", "artist:", "creator(s):", "creator:")):
            val = line.split(":", 1)[1].strip()
            if val and not author:
                author = val
        elif low.startswith("material:"):
            material = line.split(":", 1)[1].strip()
        elif low.startswith("characters:"):
            characters = line.split(":", 1)[1].strip()
        elif line.startswith("[") and "]" in line and not title_jp:
            # SauceNAO often puts bracketed E-Hentai Japanese/English doujin titles in content column
            title_jp = line

    circle, parsed_author = parse_bracket_author_circle(title_jp or title)
    if not author and parsed_author:
        author = parsed_author

    links: list[str] = []
    for a in res_pq.find(".resultcontentcolumn a").items():
        href = (a.attr("href") or "").strip()
        if not href:
            continue
        if href.startswith("/"):
            href = urljoin(SAUCENAO_BASE, href)
        if href.startswith(("http://", "https://")) and href not in links:
            links.append(href)

    primary_url = next((u for u in links if "saucenao.com/info.php" not in u), links[0] if links else "")

    img_el = res_pq.find(".resultimage img")
    thumb = (img_el.attr("data-src2") or img_el.attr("src") or "").strip()
    if thumb.startswith("/"):
        thumb = urljoin(SAUCENAO_BASE, thumb)
    elif thumb and not thumb.startswith("http"):
        thumb = urljoin(f"{SAUCENAO_BASE}/", thumb)
    if "blocked.gif" in thumb or "images/static/" in thumb:
        thumb = ""

    return UpstreamHit(
        engine="saucenao",
        title=title or title_jp,
        title_jp=title_jp,
        author=author,
        circle=circle,
        material=material,
        characters=characters,
        similarity=similarity,
        url=primary_url,
        ext_urls=links,
        thumbnail=thumb,
        source_site="SauceNAO 网页检索",
    )


async def _search_saucenao_web(image_bytes: bytes, cfg: AppConfig, start: float) -> EngineResult:
    proxy = cfg.resolve_proxy()
    try:
        async with httpx.AsyncClient(
            proxy=proxy,
            timeout=cfg.request_timeout,
            follow_redirects=True,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": "https://saucenao.com/",
                "Origin": "https://saucenao.com",
            },
        ) as client:
            resp = await client.post(
                f"{SAUCENAO_BASE}/search.php",
                files={"file": ("image.jpg", image_bytes, "image/jpeg")},
            )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("SauceNAO", exc)
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )

    elapsed = int((time.perf_counter() - start) * 1000)
    html = resp.text or ""
    low_html = html.lower()

    if resp.status_code == 429 or "search rate too high" in low_html or "daily search limit exceeded" in low_html:
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message="SauceNAO 匿名网页额度已达上限",
            hint="请在设置中填写免费的 SauceNAO API Key，或稍后再试",
            search_url=str(resp.url),
        )
    if resp.status_code >= 400:
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"SauceNAO 网页请求失败 (HTTP {resp.status_code})",
            hint="请检查代理连通性或在设置中填入 API Key",
            search_url=str(resp.url),
        )

    doc = pq(html)
    hits: list[UpstreamHit] = []
    for item_el in doc(".result").items():
        hit = _parse_web_result_block(item_el)
        if hit is not None:
            hits.append(hit)

    hits.sort(key=lambda h: -(h.similarity or 0.0))
    # Keep high confidence hits if available; otherwise keep top hits >= 38%
    high_hits = [h for h in hits if (h.similarity or 0.0) >= 50.0]
    final_hits = high_hits[:8] if high_hits else [h for h in hits if (h.similarity or 0.0) >= 38.0][:6]

    return EngineResult(
        engine="saucenao",
        status="ok" if final_hits else "empty",
        elapsed_ms=elapsed,
        hits=final_hits,
        search_url=str(resp.url),
        hint="免 Key 网页模式（在设置填入免费 API Key 可提升精度与并发额度）",
    )


async def search_saucenao(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search SauceNAO via API (if API Key configured) or Web HTML (anonymous)."""
    start = time.perf_counter()
    api_key = cfg.saucenao_api_key.strip()
    if not api_key:
        return await _search_saucenao_web(image_bytes, cfg, start)

    from PicImageSearch import Network, SauceNAO

    proxy = cfg.resolve_proxy()
    try:
        async with Network(proxies=proxy, timeout=cfg.request_timeout) as client:
            engine = SauceNAO(
                client=client,
                api_key=api_key,
                numres=8,
                minsim=30,
            )
            resp = await engine.search(file=image_bytes)
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("SauceNAO", exc)
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )

    elapsed = int((time.perf_counter() - start) * 1000)
    origin_header: dict[str, Any] = resp.origin.get("header", {}) if isinstance(resp.origin, dict) else {}
    api_status = origin_header.get("status", 0)
    api_message = str(origin_header.get("message") or "")

    if resp.status_code == 429 or (api_status and int(api_status) < 0 and "limit" in api_message.lower()):
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message="SauceNAO API 额度已耗尽或频率受限",
            hint="可清空 API Key 尝试匿名网页模式，或等待额度恢复",
        )
    if resp.status_code == 403 or (api_status and int(api_status) < 0 and "api key" in api_message.lower()):
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"SauceNAO 鉴权失败: {api_message or 'HTTP 403'}",
            hint="请检查设置中的 SauceNAO API Key 是否填写正确（留空将自动使用免 Key 网页模式）",
        )
    if api_status and int(api_status) < 0 and not resp.raw:
        return EngineResult(
            engine="saucenao",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"SauceNAO 返回错误: {api_message or api_status}",
            hint="可稍后重试或检查图片格式",
        )

    hits: list[UpstreamHit] = []
    for item in resp.raw:
        raw_data: dict[str, Any] = item.origin.get("data", {}) if isinstance(item.origin, dict) else {}
        jp_name = str(raw_data.get("jp_name") or "").strip()
        eng_name = str(raw_data.get("eng_name") or "").strip()
        title = str(item.title or jp_name or eng_name or "").strip()
        material = str(raw_data.get("material") or "").strip()
        chars_raw = raw_data.get("characters")
        characters = ", ".join(chars_raw) if isinstance(chars_raw, list) else str(chars_raw or "").strip()
        circle, parsed_author = parse_bracket_author_circle(jp_name or title or eng_name)
        author = str(item.author or parsed_author or "").strip()

        ext_urls = ensure_list_str(getattr(item, "ext_urls", []))
        if item.url and item.url not in ext_urls:
            ext_urls.insert(0, item.url)

        hits.append(
            UpstreamHit(
                engine="saucenao",
                title=title,
                title_jp=jp_name,
                author=author,
                circle=circle,
                material=material,
                characters=characters,
                similarity=round(float(item.similarity), 1) if item.similarity is not None else None,
                url=str(item.url or (ext_urls[0] if ext_urls else "")),
                ext_urls=ext_urls,
                thumbnail=str(item.thumbnail or ""),
                source_site=str(item.index_name or "SauceNAO"),
                extra={
                    "eng_name": eng_name,
                    "source": str(raw_data.get("source") or ""),
                    "short_remaining": resp.short_remaining,
                    "long_remaining": resp.long_remaining,
                },
            )
        )

    return EngineResult(
        engine="saucenao",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=str(getattr(resp, "url", "") or ""),
    )
