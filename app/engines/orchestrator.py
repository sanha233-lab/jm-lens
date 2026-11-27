"""Concurrent upstream search orchestrator with streaming per-engine callbacks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.config import AppConfig
from app.engines.ascii2d import search_ascii2d
from app.engines.ehentai import search_ehentai
from app.engines.iqdb import search_iqdb
from app.engines.models import EngineResult
from app.engines.ocr import search_ocr
from app.engines.saucenao import search_saucenao
from app.engines.yandex import search_yandex

ENGINE_HANDLERS = {
    "yandex": search_yandex,
    "ocr": search_ocr,
    "saucenao": search_saucenao,
    "ehentai": search_ehentai,
    "ascii2d": search_ascii2d,
    "iqdb": search_iqdb,
}

ENGINE_ORDER = ("yandex", "ocr", "saucenao", "ehentai", "ascii2d", "iqdb")


async def run_upstream_engines(
    image_bytes: bytes,
    cfg: AppConfig,
    enabled_engines: dict[str, bool] | None = None,
    on_engine_done: Callable[[EngineResult], Awaitable[None]] | None = None,
    ocr_image_bytes: bytes | None = None,
) -> list[EngineResult]:
    """Run all enabled upstream engines concurrently and emit results as each finishes."""
    active_map = enabled_engines if enabled_engines is not None else cfg.engines
    timeout_budget = max(10, int(cfg.request_timeout) + 6)

    async def _run_one(name: str) -> EngineResult:
        handler = ENGINE_HANDLERS[name]
        payload_bytes = ocr_image_bytes if (name == "ocr" and ocr_image_bytes is not None) else image_bytes
        try:
            return await asyncio.wait_for(handler(payload_bytes, cfg), timeout=timeout_budget)
        except TimeoutError:
            return EngineResult(
                engine=name,
                status="error",
                elapsed_ms=timeout_budget * 1000,
                error_message=f"{name} 执行超时 ({timeout_budget}s)",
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

    for name in ENGINE_ORDER:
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

    return [completed_map[name] for name in ENGINE_ORDER if name in completed_map]
