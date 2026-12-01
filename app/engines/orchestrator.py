"""Concurrent upstream search orchestrator with streaming callbacks and deep sub-crop fan-out."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable

from PIL import Image

from app.config import AppConfig
from app.engines.animetrace import search_animetrace
from app.engines.baidu import search_baidu
from app.engines.bing import search_bing
from app.engines.ehentai import search_ehentai
from app.engines.google_lens import search_google_lens
from app.engines.models import EngineResult, UpstreamHit
from app.engines.ocr import search_ocr
from app.engines.saucenao import search_saucenao
from app.engines.vlm import search_vlm_visual
from app.engines.wd_tagger import search_wd14
from app.engines.yandex import search_yandex
from app.image_utils import (
    erase_text_regions,
    generate_panel_subcrops,
    prepare_search_image,
    trim_ai_watermark_corner,
)

ENGINE_HANDLERS = {
    "yandex": search_yandex,
    "ocr": search_ocr,
    "bing": search_bing,
    "baidu": search_baidu,
    "vlm": search_vlm_visual,
    "wd14": search_wd14,
    "animetrace": search_animetrace,
    "google_lens": search_google_lens,
    "saucenao": search_saucenao,
    "ehentai": search_ehentai,
}

ENGINE_ORDER = (
    "yandex",
    "ocr",
    "bing",
    "baidu",
    "vlm",
    "wd14",
    "animetrace",
    "google_lens",
    "saucenao",
    "ehentai",
)

WAVE1_ENGINES = (
    "yandex",
    "ocr",
    "bing",
    "baidu",
    "vlm",
    "wd14",
    "animetrace",
    "saucenao",
    "ehentai",
)

WAVE2_ENGINES = ("google_lens",)


async def run_upstream_engines(
    image_bytes: bytes,
    cfg: AppConfig,
    enabled_engines: dict[str, bool] | None = None,
    on_engine_done: Callable[[EngineResult], Awaitable[None]] | None = None,
    ocr_image_bytes: bytes | None = None,
    engine_subset: Iterable[str] | None = None,
) -> list[EngineResult]:
    """Run enabled upstream engines concurrently and emit results as each finishes."""
    active_map = enabled_engines if enabled_engines is not None else cfg.engines
    subset = tuple(engine_subset) if engine_subset is not None else ENGINE_ORDER
    timeout_budget = max(12, int(cfg.request_timeout) + 8)

    async def _run_one(name: str) -> EngineResult:
        handler = ENGINE_HANDLERS[name]
        payload_bytes = ocr_image_bytes if (name == "ocr" and ocr_image_bytes is not None) else image_bytes
        per_timeout = max(timeout_budget, 28) if name in ("google_lens", "vlm") else timeout_budget
        try:
            return await asyncio.wait_for(handler(payload_bytes, cfg), timeout=per_timeout)
        except TimeoutError:
            return EngineResult(
                engine=name,
                status="error",
                elapsed_ms=per_timeout * 1000,
                error_message=f"{name} 执行超时 ({per_timeout}s)",
                hint="请检查网络或代理节点连通性",
            )
        except Exception as exc:
            return EngineResult(
                engine=name,
                status="error",
                error_message=f"{name} 内部异常: {exc}",
            )

    tasks: list[asyncio.Task[EngineResult]] = []
    skipped_results: dict[str, EngineResult] = {}

    for name in subset:
        if name not in ENGINE_HANDLERS:
            continue
        if active_map.get(name, False):
            tasks.append(asyncio.create_task(_run_one(name), name=f"engine-{name}"))
        else:
            skipped_results[name] = EngineResult(engine=name, status="skipped")

    if on_engine_done:
        for res in skipped_results.values():
            await on_engine_done(res)

    completed_map: dict[str, EngineResult] = dict(skipped_results)
    for fut in asyncio.as_completed(tasks):
        res = await fut
        completed_map[res.engine] = res
        if on_engine_done:
            await on_engine_done(res)

    return [completed_map[name] for name in subset if name in completed_map]


def merge_engine_results(
    base_results: list[EngineResult],
    extra_results: list[EngineResult],
) -> list[EngineResult]:
    """Merge multi-wave / multi-subcrop EngineResult objects, deduplicating hits per engine."""
    by_engine: dict[str, EngineResult] = {}
    seen_hits: dict[str, set[str]] = {}

    for res in [*base_results, *extra_results]:
        eng = res.engine
        cur = by_engine.get(eng)
        if cur is None:
            copied = res.model_copy(deep=True)
            by_engine[eng] = copied
            seen_hits[eng] = {
                f"{(h.title_jp or h.title).casefold()}|{h.url}" for h in copied.hits
            }
            continue

        cur.elapsed_ms = max(cur.elapsed_ms, res.elapsed_ms)
        if not cur.search_url and res.search_url:
            cur.search_url = res.search_url
        if res.status == "ok":
            cur.status = "ok"
            cur.error_message = ""
            if res.hint and not cur.hint:
                cur.hint = res.hint
            for h in res.hits:
                key = f"{(h.title_jp or h.title).casefold()}|{h.url}"
                if key not in seen_hits[eng]:
                    seen_hits[eng].add(key)
                    cur.hits.append(h)
        elif cur.status == "skipped" and res.status in ("empty", "error"):
            cur.status = res.status
            cur.error_message = res.error_message
            cur.hint = res.hint

    return [by_engine[name] for name in ENGINE_ORDER if name in by_engine]


async def run_deep_expansion(
    trimmed_img: Image.Image,
    cfg: AppConfig,
    enabled_engines: dict[str, bool],
    on_engine_done: Callable[[EngineResult], Awaitable[None]] | None = None,
    has_ai_watermark: bool = False,
    text_boxes: list[tuple[float, float, float, float]] | None = None,
    has_strong_w1: bool = False,
) -> list[EngineResult]:
    """
    Wave-2 redundant expansion:
    1) Local Edge/Chrome Google Lens on clean (and optionally watermark-trimmed / textless) image
    2) Multi-panel sub-crop fan-out across fast visual engines (Yandex/Bing/Baidu)
    3) Textless bubble-erased retry across E-Hentai/SauceNAO when Wave-1 has no strong match
    """
    extra_results: list[EngineResult] = []
    sem = asyncio.Semaphore(4)

    textless_bytes: bytes | None = None
    if text_boxes and not has_strong_w1:
        textless_img, textless_changed = erase_text_regions(trimmed_img, text_boxes)
        if textless_changed:
            textless_bytes = prepare_search_image(textless_img, max_side=1400)

    async def _run_lens() -> None:
        if not enabled_engines.get("google_lens", False):
            res = EngineResult(engine="google_lens", status="skipped")
            extra_results.append(res)
            if on_engine_done:
                await on_engine_done(res)
            return

        lens_t0 = time.perf_counter()
        main_bytes = prepare_search_image(trimmed_img)
        res = await search_google_lens(main_bytes, cfg)
        if (
            (has_ai_watermark or not res.hits)
            and trimmed_img.height >= 240
            and res.status != "error"
            and (time.perf_counter() - lens_t0) < 16.0
        ):
            wm_img = trim_ai_watermark_corner(trimmed_img)
            wm_res = await search_google_lens(prepare_search_image(wm_img), cfg, allow_retry=False)
            if wm_res.status == "ok" and wm_res.hits:
                res = merge_engine_results([res], [wm_res])[0]
        if (
            textless_bytes
            and not res.hits
            and res.status != "error"
            and (time.perf_counter() - lens_t0) < 18.0
        ):
            tl_res = await search_google_lens(textless_bytes, cfg, allow_retry=False)
            if tl_res.status == "ok" and tl_res.hits:
                res = merge_engine_results([res], [tl_res])[0]
        extra_results.append(res)
        if on_engine_done:
            await on_engine_done(res)

    async def _run_subcrop_engine(crop_name: str, sub_bytes: bytes, eng_name: str) -> EngineResult | None:
        handler = ENGINE_HANDLERS.get(eng_name)
        if not handler:
            return None
        async with sem:
            try:
                res = await asyncio.wait_for(handler(sub_bytes, cfg), timeout=max(12, int(cfg.request_timeout)))
                if res.status == "ok" and res.hits:
                    tagged: list[UpstreamHit] = []
                    for h in res.hits[:8]:
                        copy_h = h.model_copy(deep=True)
                        copy_h.extra = {**(copy_h.extra or {}), "subcrop": crop_name}
                        copy_h.source_site = f"{copy_h.source_site or eng_name} · 局部({crop_name})"
                        tagged.append(copy_h)
                    res.hits = tagged
                return res
            except Exception:
                return None

    tasks: list[Awaitable[object]] = [_run_lens()]

    subcrops = generate_panel_subcrops(trimmed_img, max_crops=3)
    fast_visual = [e for e in ("yandex", "bing", "baidu") if enabled_engines.get(e, False)]
    subcrop_coros: list[Awaitable[EngineResult | None]] = []
    for crop_name, sub_img in subcrops:
        sub_bytes = prepare_search_image(sub_img, max_side=1400)
        for eng_name in fast_visual:
            subcrop_coros.append(_run_subcrop_engine(crop_name, sub_bytes, eng_name))

    async def _run_subcrops() -> None:
        if not subcrop_coros:
            return
        sub_res_list = await asyncio.gather(*subcrop_coros)
        for r in sub_res_list:
            if isinstance(r, EngineResult) and r.status == "ok" and r.hits:
                extra_results.append(r)

    async def _run_textless_one(eng_name: str) -> EngineResult | None:
        if not textless_bytes:
            return None
        handler = ENGINE_HANDLERS.get(eng_name)
        if not handler:
            return None
        async with sem:
            try:
                res = await asyncio.wait_for(handler(textless_bytes, cfg), timeout=max(12, int(cfg.request_timeout)))
                if res.status == "ok" and res.hits:
                    tagged: list[UpstreamHit] = []
                    for h in res.hits[:8]:
                        copy_h = h.model_copy(deep=True)
                        copy_h.extra = {**(copy_h.extra or {}), "textless": True}
                        copy_h.source_site = f"{copy_h.source_site or eng_name} · 抹字重搜"
                        tagged.append(copy_h)
                    res.hits = tagged
                return res
            except Exception:
                return None

    async def _run_textless_visual() -> None:
        if not textless_bytes:
            return
        tl_engines = [e for e in ("ehentai", "saucenao") if enabled_engines.get(e, False)]
        if not tl_engines:
            return
        tl_res_list = await asyncio.gather(*(_run_textless_one(e) for e in tl_engines))
        for r in tl_res_list:
            if isinstance(r, EngineResult) and r.status == "ok" and r.hits:
                extra_results.append(r)

    tasks.append(_run_subcrops())
    if textless_bytes:
        tasks.append(_run_textless_visual())
    await asyncio.gather(*tasks)
    return extra_results
