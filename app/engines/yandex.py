"""Yandex reverse image search adapter (strong on B&W and cropped manga pages)."""

from __future__ import annotations

import time

from PicImageSearch import Network, Yandex

from app.config import AppConfig
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit


async def search_yandex(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search Yandex Images via PicImageSearch and normalize webpage hits."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()

    try:
        async with Network(proxies=proxy, timeout=cfg.request_timeout) as client:
            engine = Yandex(client=client)
            resp = await engine.search(file=image_bytes)
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("Yandex", exc)
        return EngineResult(
            engine="yandex",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )

    elapsed = int((time.perf_counter() - start) * 1000)
    resp_url = str(getattr(resp, "url", "") or "")
    raw_html = ""
    try:
        raw_html = resp.origin.outer_html() if resp.origin else ""
    except Exception:
        raw_html = str(resp.origin or "")

    low_url = resp_url.lower()
    low_html = raw_html.lower()
    if not resp.raw and ("showcaptcha" in low_url or "smartcaptcha" in low_html or "are you not a robot" in low_html):
        return EngineResult(
            engine="yandex",
            status="error",
            elapsed_ms=elapsed,
            error_message="Yandex 触发人机验证码",
            hint="可尝试切换代理出口 IP，或点击「原站结果」手动完成验证",
            search_url=resp_url,
        )

    hits: list[UpstreamHit] = []
    for item in resp.raw[:20]:
        title = str(getattr(item, "title", "") or "").strip()
        url = str(getattr(item, "url", "") or "").strip()
        if not (title or url):
            continue
        hits.append(
            UpstreamHit(
                engine="yandex",
                title=title,
                url=url,
                ext_urls=[url] if url else [],
                thumbnail=str(getattr(item, "thumbnail", "") or ""),
                source_site=str(getattr(item, "source", "") or "Yandex"),
                extra={
                    "content": str(getattr(item, "content", "") or ""),
                    "size": str(getattr(item, "size", "") or ""),
                },
            )
        )

    return EngineResult(
        engine="yandex",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=resp_url,
    )
