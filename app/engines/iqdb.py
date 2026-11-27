"""IQDB reverse image search adapter with explicit multipart filename/MIME."""

from __future__ import annotations

import asyncio
import time

import httpx
from PicImageSearch.model.iqdb import IqdbResponse

from app.config import AppConfig
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import DEFAULT_USER_AGENT


async def search_iqdb(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search IQDB via standard multipart upload and parse results."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()

    total_timeout = min(12, cfg.request_timeout)
    try:
        async with httpx.AsyncClient(
            proxy=proxy,
            timeout=total_timeout,
            follow_redirects=True,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        ) as client:
            resp = await asyncio.wait_for(
                client.post(
                    "https://iqdb.org/",
                    files={"file": ("image.jpg", image_bytes, "image/jpeg")},
                ),
                timeout=total_timeout,
            )
            resp.raise_for_status()
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("IQDB", exc)
        return EngineResult(
            engine="iqdb",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )

    elapsed = int((time.perf_counter() - start) * 1000)
    parsed = IqdbResponse(resp.text or "", str(resp.url or "https://iqdb.org/"))
    hits: list[UpstreamHit] = []
    for item in parsed.raw[:10]:
        content = str(getattr(item, "content", "") or "")
        if "no relevant matches" in content.lower():
            continue
        url = str(getattr(item, "url", "") or "").strip()
        ext_urls: list[str] = [url] if url else []
        for other in getattr(item, "other_source", []) or []:
            other_url = other.get("url") if isinstance(other, dict) else ""
            if other_url and other_url not in ext_urls:
                ext_urls.append(str(other_url))

        source = str(getattr(item, "source", "") or "IQDB").strip()
        sim = getattr(item, "similarity", None)
        hits.append(
            UpstreamHit(
                engine="iqdb",
                title=f"{source} 匹配 ({content or 'Match'})" if content else source,
                similarity=round(float(sim), 1) if sim is not None else None,
                url=url,
                ext_urls=ext_urls,
                thumbnail=str(getattr(item, "thumbnail", "") or ""),
                source_site=source,
                extra={"size": str(getattr(item, "size", "") or ""), "content": content},
            )
        )

    return EngineResult(
        engine="iqdb",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=str(getattr(parsed, "url", "") or str(resp.url or "")),
    )
