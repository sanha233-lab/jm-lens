"""Baidu reverse image search adapter via PicImageSearch.BaiDu."""

from __future__ import annotations

import os
import re
import tempfile
import time
from urllib.parse import urlparse

from PicImageSearch import BaiDu, Network

from app.config import AppConfig
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import DEFAULT_USER_AGENT

HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_baidu_title(item) -> str:
    origin = getattr(item, "origin", None) or {}
    raw = (
        getattr(item, "title", "")
        or origin.get("fromPageTitle")
        or origin.get("title")
        or origin.get("textHost")
        or ""
    )
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    cleaned = HTML_TAG_RE.sub("", str(raw))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


async def search_baidu(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Query Baidu ShiTu and return titled visual/exact matches."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()
    timeout = min(20, max(8, cfg.request_timeout))

    fd, tmp_path = tempfile.mkstemp(prefix="jmlens_bd_", suffix=".jpg")
    os.close(fd)
    try:
        with open(tmp_path, "wb") as f:
            f.write(image_bytes)

        async with Network(
            proxies=proxy,
            timeout=timeout,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        ) as client:
            engine = BaiDu(client=client)
            resp = await engine.search(file=tmp_path)

        hits: list[UpstreamHit] = []
        seen: set[str] = set()

        def _append_items(items, sim_score: float) -> None:
            for item in items:
                title = _clean_baidu_title(item)
                url = (getattr(item, "url", "") or "").strip()
                if not title or len(title) < 2:
                    continue
                key = title.casefold()
                if key in seen:
                    continue
                seen.add(key)
                host = (urlparse(url).hostname or "").replace("www.", "") if url else "百度识图"
                hits.append(
                    UpstreamHit(
                        engine="baidu",
                        title=title,
                        similarity=sim_score,
                        url=url,
                        thumbnail=(getattr(item, "thumbnail", "") or "").strip(),
                        source_site=host or "百度识图",
                    )
                )
                if len(hits) >= 15:
                    return

        _append_items(getattr(resp, "exact_matches", []) or [], 86.0)
        if len(hits) < 15:
            _append_items((getattr(resp, "raw", []) or [])[:20], 70.0)

        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="baidu",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
            search_url=getattr(resp, "url", "") or "",
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        msg, hint = classify_engine_error("百度识图", exc)
        return EngineResult(
            engine="baidu",
            status="error",
            elapsed_ms=elapsed,
            error_message=msg,
            hint=hint,
        )
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
