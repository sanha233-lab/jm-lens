"""ASCII2D reverse image search adapter using curl_cffi Chrome impersonation."""

from __future__ import annotations

import time

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from PicImageSearch.model.ascii2d import Ascii2DResponse

from app.config import AppConfig
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit
from app.jm.client import ensure_ascii_ca_bundle


async def search_ascii2d(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search ASCII2D (color or bovw feature mode) with Chrome TLS impersonation."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()

    mp = CurlMime()
    mp.addpart(name="file", content_type="image/jpeg", filename="image.jpg", data=image_bytes)

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            timeout=cfg.request_timeout,
            verify=ensure_ascii_ca_bundle(),
        ) as session:
            resp = await session.post(
                "https://ascii2d.net/search/file",
                multipart=mp,
                headers={"Referer": "https://ascii2d.net/", "Origin": "https://ascii2d.net"},
                allow_redirects=True,
            )
            final_url = str(resp.url or "")
            html = resp.text or ""
            low_html = html.lower()
            is_cf = resp.status_code == 403 or any(
                marker in low_html
                for marker in ("just a moment", "cf-browser-verification", "attention required", "challenge-platform")
            )
            if not is_cf and cfg.ascii2d_bovw and "/color/" in final_url:
                bovw_url = final_url.replace("/color/", "/bovw/")
                resp2 = await session.get(bovw_url, allow_redirects=True)
                if resp2.status_code < 400:
                    resp = resp2
                    final_url = str(resp2.url or bovw_url)
                    html = resp2.text or ""
                    low_html = html.lower()
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("ASCII2D", exc)
        return EngineResult(
            engine="ascii2d",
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
    if resp.status_code == 403 or any(
        marker in low_html
        for marker in ("just a moment", "cf-browser-verification", "attention required", "challenge-platform")
    ):
        return EngineResult(
            engine="ascii2d",
            status="error",
            elapsed_ms=elapsed,
            error_message="ASCII2D 触发 Cloudflare 人机验证 (403)",
            hint="可尝试切换代理出口节点，或重点参考 Yandex / SauceNAO / E-Hentai 结果",
            search_url=final_url,
        )

    parsed = Ascii2DResponse(html, final_url)
    hits: list[UpstreamHit] = []
    for item in parsed.raw[:10]:
        title = str(getattr(item, "title", "") or "").strip()
        author = str(getattr(item, "author", "") or "").strip()
        url = str(getattr(item, "url", "") or "").strip()
        ext_urls: list[str] = []
        for u in getattr(item, "url_list", []) or []:
            href = getattr(u, "href", "") if not isinstance(u, str) else u
            if href and href not in ext_urls:
                ext_urls.append(str(href))
        if not url and ext_urls:
            url = ext_urls[0]

        if not (title or author or url):
            continue

        hits.append(
            UpstreamHit(
                engine="ascii2d",
                title=title,
                author=author,
                similarity=None,
                url=url,
                ext_urls=ext_urls,
                thumbnail=str(getattr(item, "thumbnail", "") or ""),
                source_site="ASCII2D 特征检索" if cfg.ascii2d_bovw else "ASCII2D 色合检索",
                extra={"detail": str(getattr(item, "detail", "") or "")},
            )
        )

    return EngineResult(
        engine="ascii2d",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=final_url,
    )
