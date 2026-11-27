"""AnimeTrace anime/galgame character identification engine."""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.config import AppConfig
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import load_image_from_bytes, prepare_search_image

ANIMETRACE_URL = "https://api.animetrace.com/v1/search"


def parse_animetrace_response(data: dict[str, Any]) -> list[UpstreamHit]:
    """Parse AnimeTrace /v1/search JSON payload into normalized UpstreamHit items."""
    if not isinstance(data, dict) or data.get("code") not in (0, None):
        return []
    boxes = data.get("data")
    if not isinstance(boxes, list):
        return []

    hits: list[UpstreamHit] = []
    seen: set[str] = set()

    for box in boxes[:3]:
        if not isinstance(box, dict):
            continue
        not_conf = bool(box.get("not_confident"))
        chars = box.get("character") or []
        if not isinstance(chars, list):
            continue
        limit = 1 if not_conf else 2
        added = 0
        for item in chars:
            if not isinstance(item, dict):
                continue
            work = str(item.get("work") or "").strip()
            char = str(item.get("character") or "").strip()
            if not work and not char:
                continue
            key = f"{work.casefold()}|{char.casefold()}"
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                UpstreamHit(
                    engine="animetrace",
                    title=f"{work} {char}".strip(),
                    material=work,
                    characters=char,
                    similarity=48.0 if not_conf else 84.0,
                    source_site="AnimeTrace 低置信参考" if not_conf else "AnimeTrace 角色识别",
                    extra={"not_confident": not_conf},
                )
            )
            added += 1
            if added >= limit:
                break

    return hits


async def search_animetrace(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Query AnimeTrace anime character endpoint with auto-compressed JPEG."""
    start = time.perf_counter()
    try:
        img = load_image_from_bytes(image_bytes)
        compressed = prepare_search_image(img, max_side=1024, quality=84)
        timeout = max(10, min(25, int(cfg.request_timeout)))
        async with httpx.AsyncClient(
            proxy=cfg.resolve_proxy(),
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.post(
                ANIMETRACE_URL,
                files={"file": ("query.jpg", compressed, "image/jpeg")},
                data={"is_multi": "1", "model": "pre_stable"},
            )
            resp.raise_for_status()
            payload = resp.json()

        hits = parse_animetrace_response(payload)
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="animetrace",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="animetrace",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"AnimeTrace 识图异常: {str(exc)[:110]}",
            hint="AnimeTrace 为可选补充引擎，异常时自动跳过",
        )
