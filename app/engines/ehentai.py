"""E-Hentai / ExHentai reverse image search adapter using curl_cffi Chrome TLS impersonation."""

from __future__ import annotations

import time

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from PicImageSearch.model.ehentai import EHentaiResponse

from app.config import AppConfig
from app.engines.common import (
    classify_engine_error,
    parse_bracket_author_circle,
    sanitize_cookies,
)
from app.engines.models import EngineResult, UpstreamHit
from app.jm.client import ensure_ascii_ca_bundle


def _cookies_to_dict(cookie_str: str | None) -> dict[str, str]:
    if not cookie_str:
        return {}
    out: dict[str, str] = {}
    for part in cookie_str.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


async def search_ehentai(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search E-Hentai or ExHentai with Chrome TLS fingerprint to bypass Varnish 403."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()
    cookie_str = sanitize_cookies(cfg.ehentai_cookies)
    cookie_dict = _cookies_to_dict(cookie_str)
    use_ex = bool(cfg.use_exhentai and cookie_dict)

    lookup_url = (
        "https://upld.exhentai.org/upld/image_lookup.php"
        if use_ex
        else "https://upld.e-hentai.org/image_lookup.php"
    )
    referer = "https://exhentai.org/" if use_ex else "https://e-hentai.org/"

    mp = CurlMime()
    mp.addpart(name="sfile", content_type="image/jpeg", filename="image.jpg", data=image_bytes)
    mp.addpart(name="fs_similar", data=b"on")

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            cookies=cookie_dict or None,
            timeout=cfg.request_timeout,
            verify=ensure_ascii_ca_bundle(),
        ) as session:
            resp = await session.post(
                lookup_url,
                multipart=mp,
                headers={"Referer": referer},
                allow_redirects=True,
            )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("E-Hentai", exc)
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )
    finally:
        try:
            mp.close()
        except Exception:
            pass

    elapsed = int((time.perf_counter() - start) * 1000)
    html = resp.text or ""
    low_html = html.lower()
    final_url = str(resp.url or "")

    if resp.status_code == 403 or "administrative rules" in low_html:
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message="E-Hentai 拒绝当前 IP 请求 (HTTP 403)",
            hint="请切换代理出口节点或配置 E站 Cookie",
            search_url=final_url,
        )

    if "temporarily banned" in low_html or "excessive page loads" in low_html:
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message="当前 IP 暂时被 E-Hentai 限流封禁",
            hint="请切换代理节点后重试",
            search_url=final_url,
        )

    parsed = EHentaiResponse(html, final_url)

    if use_ex and not parsed.raw and ("exhentai.org" in final_url or len(html) < 500):
        if "itg" not in low_html and "no unfiltered results" not in low_html:
            return EngineResult(
                engine="ehentai",
                status="error",
                elapsed_ms=elapsed,
                error_message="ExHentai (里站) 认证失败或返回空页面",
                hint="请检查设置中的 E站 Cookie 是否有效，或暂时关闭里站开关",
                search_url=final_url,
            )

    hits: list[UpstreamHit] = []
    for item in parsed.raw[:12]:
        title = str(item.title or "").strip()
        circle, author = parse_bracket_author_circle(title)
        gallery_type = str(getattr(item, "type", "") or "").strip()
        url = str(getattr(item, "url", "") or "").strip()
        tags = [str(t) for t in (getattr(item, "tags", None) or []) if str(t).strip()]

        if not author:
            for tag in tags:
                if tag.startswith("artist:"):
                    author = tag.split(":", 1)[1].strip()
                    break
        if not circle:
            for tag in tags:
                if tag.startswith("group:"):
                    circle = tag.split(":", 1)[1].strip()
                    break

        hits.append(
            UpstreamHit(
                engine="ehentai",
                title=title,
                title_jp="",
                author=author,
                circle=circle,
                similarity=None,
                url=url,
                ext_urls=[url] if url else [],
                thumbnail=str(getattr(item, "thumbnail", "") or ""),
                source_site=f"{'ExHentai' if use_ex else 'E-Hentai'} ({gallery_type})" if gallery_type else ("ExHentai" if use_ex else "E-Hentai"),
                tags=tags,
                extra={"date": str(getattr(item, "date", "") or "")},
            )
        )

    return EngineResult(
        engine="ehentai",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=final_url,
    )
