"""FastAPI backend for JM Lens reverse image search and JMComic matching."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import AppConfig, ConfigManager, detect_system_proxy
from app.engines.browser_helper import find_system_browser
from app.engines.common import extract_ehentai_cookies
from app.engines.dialogue_web import search_dialogue_web, select_rare_dialogue_queries
from app.engines.ehentai import capture_exhentai_cookies_via_browser
from app.engines.models import EngineResult, ExtractedClue, JmCandidate, SearchPayload, UpstreamHit
from app.engines.ocr import get_cached_ocr_text_boxes
from app.engines.orchestrator import (
    ENGINE_ORDER,
    WAVE1_ENGINES,
    merge_engine_results,
    run_deep_expansion,
    run_upstream_engines,
)
from app.engines.vlm import (
    _is_cyrillic_title,
    _is_foreign_title,
    synthesize_clues_with_vlm,
    test_vlm_connection,
    transliterate_latin_titles,
)
from app.engines.wd_tagger import get_wd14_status, start_wd14_download
from app.image_utils import (
    DEFAULT_USER_AGENT,
    auto_trim_borders,
    compute_visual_signature,
    crop_normalized,
    download_image_url,
    is_safe_public_http_url,
    load_image_from_bytes,
    prepare_search_image,
    save_thumbnail,
)
from app.jm.client import JmClientWrapper
from app.jm.clue_extractor import extract_clues_from_engine_results
from app.jm.matcher import (
    build_jm_web_url,
    collect_niche_creator_leads,
    expand_niche_author_candidates,
    group_candidate_versions,
    match_clues_to_jm,
    rank_manual_jm_results,
)
from app.jm.metadata_bridge import resolve_cross_site_metadata
from app.jm.page_verifier import (
    apply_page_match_to_candidate,
    prepare_query_features,
    verify_candidates_pages,
    verify_single_album,
)
from app.paths import get_thumbs_dir, get_web_dir
from app.storage import StorageManager, utc_now_iso

SAFE_THUMB_RE = re.compile(r"^[a-zA-Z0-9_.-]+\.(?:jpg|jpeg|png|webp)$")


def _prune_proxy_cache(cache_dir: Path, max_entries: int = 300) -> None:
    """Keep cached upstream thumbnails bounded by deleting oldest files."""
    try:
        bins = sorted(cache_dir.glob("*.bin"), key=lambda p: p.stat().st_mtime)
        excess = len(bins) - max_entries
        if excess <= 0:
            return
        for old_bin in bins[:excess]:
            old_bin.unlink(missing_ok=True)
            old_bin.with_suffix(".type").unlink(missing_ok=True)
    except OSError:
        pass


def _is_wave1_high_confidence(cands: list[JmCandidate]) -> bool:
    """Return True when Wave 1 already produced a high-confidence candidate worth early verification."""
    if not cands:
        return False
    top = cands[0]
    if top.is_fallback or top.score < 92.0:
        return False
    reasons = set(top.match_reasons or [])
    if "直连车牌命中" in reasons or "封面视觉高度一致" in reasons:
        return True
    has_title = "核心书名高度匹配" in reasons
    has_author = "画师/社团完全吻合" in reasons or "画师/社团相似" in reasons
    return has_title and has_author


def _select_hits_for_vlm_synthesis(hits: list[UpstreamHit], limit: int = 25) -> list[UpstreamHit]:
    """Select diverse top hits across engines so Wave 2 Google Lens and E-Hentai hits aren't crowded out."""
    priority = ("ehentai", "saucenao", "google_lens", "bing", "baidu", "wd14", "animetrace", "yandex", "ocr", "vlm")
    by_eng: dict[str, list[UpstreamHit]] = {}
    for h in hits:
        by_eng.setdefault(h.engine, []).append(h)
    selected: list[UpstreamHit] = []
    for eng in priority:
        cap = 5 if eng in ("ehentai", "google_lens", "yandex") else 3
        for item in (by_eng.get(eng) or [])[:cap]:
            selected.append(item)
            if len(selected) >= limit:
                return selected
    for eng, items in by_eng.items():
        if eng not in priority:
            for item in items[:3]:
                selected.append(item)
                if len(selected) >= limit:
                    return selected
    return selected[:limit]


@dataclass
class SearchJob:
    """Tracks live progress and SSE event replay for an asynchronous search pipeline."""

    job_id: str
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    subscribers: list[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = field(default_factory=list)
    done: bool = False
    payload: SearchPayload | None = None
    query_bytes: bytes = b""
    ocr_lines: list[str] = field(default_factory=list)

    def emit(self, event_name: str, data: dict[str, Any]) -> None:
        item = (event_name, data)
        self.events.append(item)
        for q in self.subscribers:
            q.put_nowait(item)

    def finish(self) -> None:
        self.done = True
        for q in self.subscribers:
            q.put_nowait(None)

    def subscribe(self) -> tuple[list[tuple[str, dict[str, Any]]], asyncio.Queue[tuple[str, dict[str, Any]] | None], bool]:
        q: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        snapshot = list(self.events)
        done = self.done
        if not done:
            self.subscribers.append(q)
        return snapshot, q, done


class JmManualSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)
    page: int = Field(default=1, ge=1, le=20)


class JmVerifyAlbumRequest(BaseModel):
    album_id: str = Field(..., min_length=1, max_length=32)
    job_id: str = ""
    thumb_filename: str = ""
    full_scan: bool = True


class FavoriteCreateRequest(BaseModel):
    album_id: str = Field(..., min_length=1, max_length=32)
    title: str = Field(..., min_length=1, max_length=500)
    author: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    note: str = ""


class ExternalUrlRequest(BaseModel):
    url: str = Field(..., min_length=5, max_length=2000)


class ExhentaiLoginRequest(BaseModel):
    browser_executable: str | None = None
    proxy_mode: str | None = None
    custom_proxy: str | None = None


class ExhentaiImportRequest(BaseModel):
    cookies: str = Field(default="", max_length=32000)


class ConfigUpdateRequest(BaseModel):
    proxy_mode: str | None = None
    custom_proxy: str | None = None
    engines: dict[str, bool] | None = None
    saucenao_api_key: str | None = None
    ehentai_cookies: str | None = None
    use_exhentai: bool | None = None
    ascii2d_bovw: bool | None = None
    jm_domains: list[str] | str | None = None
    jm_use_proxy: bool | None = None
    copy_format: str | None = None
    jm_web_base: str | None = None
    request_timeout: int | None = None
    search_mode: str | None = None
    vlm_provider: str | None = None
    vlm_base_url: str | None = None
    vlm_api_key: str | None = None
    vlm_model: str | None = None
    vlm_fallback_model: str | None = None
    vlm_system_prompt: str | None = None
    browser_executable: str | None = None
    enable_page_verify: bool | None = None
    page_verify_top_n: int | None = None
    page_verify_budget_sec: int | None = None
    group_alt_versions: bool | None = None


def create_app(
    config_manager: ConfigManager | None = None,
    storage: StorageManager | None = None,
    jm_client: JmClientWrapper | None = None,
    thumbs_dir: Path | None = None,
    web_dir: Path | None = None,
    upstream_runner: Any = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg_mgr = config_manager or ConfigManager()
    resolved_thumbs = thumbs_dir or get_thumbs_dir()
    resolved_thumbs.mkdir(parents=True, exist_ok=True)
    store = storage or StorageManager(thumbs_dir=resolved_thumbs)
    jm = jm_client or JmClientWrapper(thumbs_dir=resolved_thumbs)
    resolved_web = web_dir or get_web_dir()
    run_engines = upstream_runner or run_upstream_engines

    app = FastAPI(title="JM Lens", version="3.3.0")
    jobs: dict[str, SearchJob] = {}
    proxy_img_cache_dir = resolved_thumbs / "proxy_cache"
    proxy_img_cache_dir.mkdir(parents=True, exist_ok=True)

    app.state.config_manager = cfg_mgr
    app.state.storage = store
    app.state.jm_client = jm
    app.state.jobs = jobs

    def _prune_jobs() -> None:
        if len(jobs) <= 30:
            return
        finished_ids = [jid for jid, job in jobs.items() if job.done]
        for jid in finished_ids[: max(0, len(jobs) - 25)]:
            jobs.pop(jid, None)

    def _resolve_safe_thumb_file(thumb_filename: str, must_exist: bool = True) -> Path | None:
        clean = (thumb_filename or "").strip()
        if not clean or not SAFE_THUMB_RE.match(clean):
            return None
        base_dir = resolved_thumbs.resolve()
        target = (base_dir / clean).resolve()
        if target.parent != base_dir:
            return None
        if must_exist and not target.is_file():
            return None
        return target

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        return {
            "status": "ok",
            "version": "3.3.0",
            "effective_proxy": cfg.resolve_proxy(),
            "detected_system_proxy": detect_system_proxy(),
        }

    @app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        data = cfg.model_dump()
        data["effective_proxy"] = cfg.resolve_proxy()
        data["detected_system_proxy"] = detect_system_proxy()
        return data

    @app.put("/api/config")
    async def update_config(body: ConfigUpdateRequest) -> dict[str, Any]:
        patch = body.model_dump(exclude_none=True)
        cfg = cfg_mgr.update(patch)
        data = cfg.model_dump()
        data["effective_proxy"] = cfg.resolve_proxy()
        data["detected_system_proxy"] = detect_system_proxy()
        return data

    @app.post("/api/test-connection")
    async def test_connection() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        proxy = cfg.resolve_proxy()
        timeout = min(12, cfg.request_timeout)

        async def _probe_http(name: str, url: str) -> dict[str, Any]:
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(
                    proxy=proxy,
                    timeout=timeout,
                    follow_redirects=True,
                    headers={"User-Agent": DEFAULT_USER_AGENT},
                ) as client:
                    resp = await client.get(url)
                ms = int((time.perf_counter() - t0) * 1000)
                ok = resp.status_code < 400
                msg = f"HTTP {resp.status_code}"
                if resp.status_code == 403 and "cloudflare" in resp.text.lower():
                    msg = "HTTP 403 (Cloudflare 验证)"
                return {"name": name, "ok": ok, "latency_ms": ms, "message": msg}
            except Exception as exc:
                ms = int((time.perf_counter() - t0) * 1000)
                return {"name": name, "ok": False, "latency_ms": ms, "message": str(exc)[:140]}

        eh_url = "https://exhentai.org" if (cfg.use_exhentai and cfg.ehentai_cookies.strip()) else "https://e-hentai.org"
        browser_path = find_system_browser(cfg.browser_executable)

        async def _probe_google_lens() -> dict[str, Any]:
            res = await _probe_http("Google Lens (本机浏览器)", "https://www.google.com/imghp?hl=en")
            if not browser_path:
                res["ok"] = False
                res["message"] = "未检测到本机 Edge / Chrome"
            else:
                exe_name = Path(browser_path).name
                res["message"] = f"{exe_name} 就绪 · {res['message']}"
            return res

        wd_status = get_wd14_status()
        wd_res = {
            "name": "WD14 角色模型 (本地)",
            "ok": bool(wd_status["installed"]),
            "latency_ms": 0,
            "message": f"已就绪 ({wd_status['size_mb']}MB)" if wd_status["installed"] else "未下载（设置中一键获取）",
        }

        probes = await asyncio.gather(
            jm.test_connection(cfg),
            _probe_http("Yandex", "https://yandex.com/images/"),
            _probe_http("Bing 视觉", "https://www.bing.com/images"),
            _probe_http("百度识图", "https://graph.baidu.com"),
            _probe_google_lens(),
            _probe_http("AnimeTrace", "https://www.animetrace.com"),
            _probe_http("SauceNAO", "https://saucenao.com"),
            _probe_http("E-Hentai", eh_url),
            test_vlm_connection(cfg),
        )
        jm_res = probes[0]
        vlm_res = probes[-1]
        return {
            "effective_proxy": proxy,
            "detected_system_proxy": detect_system_proxy(),
            "services": [
                {"name": "禁漫接口 (JM)", **jm_res},
                *probes[1:-1],
                wd_res,
                {"name": "VLM 侦探大脑 (可选)", **vlm_res},
            ],
        }

    @app.get("/api/models/wd14/status")
    async def wd14_model_status() -> dict[str, Any]:
        return get_wd14_status()

    @app.post("/api/models/wd14/download")
    async def wd14_model_download() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        return start_wd14_download(cfg)

    @app.post("/api/ehentai/login-cookies")
    async def capture_exhentai_cookies(body: ExhentaiLoginRequest | None = None) -> dict[str, Any]:
        cfg = cfg_mgr.load()
        run_cfg = cfg
        if body is not None:
            patch = body.model_dump(exclude_none=True)
            if patch:
                merged = cfg.model_dump()
                merged.update(patch)
                run_cfg = AppConfig.model_validate(merged)
        res = await capture_exhentai_cookies_via_browser(run_cfg, timeout_sec=180)
        if res.get("ok") and res.get("cookies"):
            updated = cfg_mgr.update(
                {
                    "ehentai_cookies": res["cookies"],
                    "use_exhentai": bool(res.get("has_exhentai")),
                }
            )
            cfg_data = updated.model_dump()
            cfg_data["effective_proxy"] = updated.resolve_proxy()
            cfg_data["detected_system_proxy"] = detect_system_proxy()
            return {
                "ok": True,
                "has_exhentai": bool(res.get("has_exhentai")),
                "cookie_names": res.get("cookie_names", []),
                "message": res.get("message", ""),
                "config": cfg_data,
            }
        return {
            "ok": False,
            "has_exhentai": False,
            "cookie_names": [],
            "message": res.get("message", "获取失败"),
        }

    def _extension_cors_headers(request: Request) -> dict[str, str]:
        origin = (request.headers.get("origin") or "").strip()
        if origin.startswith("chrome-extension://"):
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Vary": "Origin",
            }
        return {}

    @app.options("/api/ehentai/import-cookies")
    async def import_exhentai_cookies_preflight(request: Request) -> Response:
        return Response(status_code=204, headers=_extension_cors_headers(request))

    @app.post("/api/ehentai/import-cookies")
    async def import_exhentai_cookies(body: ExhentaiImportRequest, request: Request) -> JSONResponse:
        cors_headers = _extension_cors_headers(request)
        cleaned, has_ex = extract_ehentai_cookies(body.cookies)
        if not cleaned:
            return JSONResponse(
                {
                    "ok": False,
                    "has_exhentai": False,
                    "cookie_names": [],
                    "message": "未识别到有效的 ipb_member_id 和 ipb_pass_hash",
                },
                headers=cors_headers,
            )
        cfg_mgr.update({"ehentai_cookies": cleaned, "use_exhentai": has_ex})
        names = [k for k in ("ipb_member_id", "ipb_pass_hash", "igneous") if f"{k}=" in cleaned]
        msg = (
            "已导入 ExHentai (里站) Cookie 并自动启用里站识图"
            if has_ex
            else "已导入 E-Hentai 基础 Cookie（未包含有效 igneous，暂未启用里站）"
        )
        return JSONResponse(
            {
                "ok": True,
                "has_exhentai": has_ex,
                "cookie_names": names,
                "message": msg,
            },
            headers=cors_headers,
        )

    async def _load_input_image(
        file: UploadFile | None,
        image_url: str | None,
        cfg: AppConfig,
    ) -> tuple[bytes, str]:
        if file is not None:
            raw = await file.read()
            if not raw:
                raise HTTPException(status_code=400, detail="上传的图片文件为空")
            label = file.filename or "本地图片"
            return raw, label
        if image_url and image_url.strip():
            raw = await download_image_url(
                image_url.strip(),
                proxy=cfg.resolve_proxy(),
                timeout=cfg.request_timeout,
            )
            return raw, image_url.strip()[:80]
        raise HTTPException(status_code=400, detail="请提供图片文件或图片链接")

    @app.post("/api/preview-preprocess")
    async def preview_preprocess(
        file: UploadFile | None = File(default=None),
        image_url: str | None = Form(default=None),
        auto_trim: bool = Form(default=True),
    ) -> dict[str, Any]:
        cfg = cfg_mgr.load()
        try:
            raw, _ = await _load_input_image(file, image_url, cfg)
            img = load_image_from_bytes(raw)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"图片解析失败: {exc}") from exc

        w, h = img.size
        crop_info = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "trimmed": False}
        if auto_trim:
            _, crop_info = auto_trim_borders(img)
        return {"width": w, "height": h, "crop": crop_info}

    @app.post("/api/search")
    async def start_search(
        file: UploadFile | None = File(default=None),
        image_url: str | None = Form(default=None),
        crop_x: float | None = Form(default=None),
        crop_y: float | None = Form(default=None),
        crop_w: float | None = Form(default=None),
        crop_h: float | None = Form(default=None),
        auto_trim: bool = Form(default=False),
        engines_json: str | None = Form(default=None),
        source_label: str | None = Form(default=None),
        search_mode: str | None = Form(default=None),
        hint_author: str | None = Form(default=None),
    ) -> dict[str, Any]:
        cfg = cfg_mgr.load()
        try:
            raw, inferred_label = await _load_input_image(file, image_url, cfg)
            img = load_image_from_bytes(raw)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"读取图片失败: {exc}") from exc

        crop_box: dict[str, Any] | None = None
        if None not in (crop_x, crop_y, crop_w, crop_h):
            img = crop_normalized(img, crop_x, crop_y, crop_w, crop_h)  # type: ignore[arg-type]
            crop_box = {
                "x": round(float(crop_x), 4),  # type: ignore[arg-type]
                "y": round(float(crop_y), 4),  # type: ignore[arg-type]
                "w": round(float(crop_w), 4),  # type: ignore[arg-type]
                "h": round(float(crop_h), 4),  # type: ignore[arg-type]
                "trimmed": False,
            }
        elif auto_trim:
            img, crop_box = auto_trim_borders(img)

        enabled_engines = dict(cfg.engines)
        if engines_json:
            try:
                override = json.loads(engines_json)
                if isinstance(override, dict):
                    for k in ENGINE_ORDER:
                        if k in override:
                            enabled_engines[k] = bool(override[k])
            except Exception:
                pass

        if not any(enabled_engines.values()):
            raise HTTPException(status_code=400, detail="请至少启用一个识图引擎")

        effective_mode = "fast" if (search_mode or cfg.search_mode) == "fast" else "deep"
        trimmed_img = img
        search_bytes = prepare_search_image(trimmed_img)
        ocr_bytes = prepare_search_image(trimmed_img, max_side=2800, quality=92) if enabled_engines.get("ocr") else None
        query_sig = compute_visual_signature(trimmed_img)
        job_id = uuid.uuid4().hex[:12]
        thumb_filename = f"query_{job_id}.jpg"
        save_thumbnail(trimmed_img, resolved_thumbs / thumb_filename)

        _prune_jobs()
        job = SearchJob(job_id=job_id, query_bytes=search_bytes)
        jobs[job_id] = job
        final_label = (source_label or inferred_label or "截图搜索")[:100]
        clean_hint = (hint_author or "").strip()[:80]

        def _inject_hint_clue(
            auto_list: list[ExtractedClue],
            all_list: list[ExtractedClue],
        ) -> tuple[list[ExtractedClue], list[ExtractedClue]]:
            if not clean_hint:
                return auto_list, all_list
            hint_clue = ExtractedClue(
                query=clean_hint,
                kind="author",
                weight=1.35,
                source_engine="user_hint",
                source_engines=["user_hint"],
                label="指定画师/社团",
            )
            new_auto = (
                [hint_clue, *auto_list]
                if all(c.query.casefold() != clean_hint.casefold() for c in auto_list)
                else list(auto_list)
            )
            new_all = (
                [hint_clue, *all_list]
                if all(c.query.casefold() != clean_hint.casefold() for c in all_list)
                else list(all_list)
            )
            return new_auto, new_all

        def _extract_ocr_dialogue_lines(results: list[EngineResult], clues_list: list[ExtractedClue]) -> list[str]:
            lines: list[str] = []
            for er in results:
                if er.engine == "ocr":
                    for h in er.hits:
                        raw_t = str((h.extra or {}).get("raw_text") or h.title or "").strip()
                        if len(raw_t) >= 4 and raw_t not in lines:
                            lines.append(raw_t)
            for cl in clues_list:
                if cl.source_engine == "ocr" and len(cl.query) >= 4 and cl.query not in lines:
                    lines.append(cl.query)
            return lines[:10]

        def _apply_grouping(cands: list[JmCandidate]) -> list[JmCandidate]:
            if not cfg.group_alt_versions or not cands:
                return cands
            return group_candidate_versions(cands)

        def _extract_vlm_extras(results: list[EngineResult]) -> tuple[bool, list[str]]:
            has_wm = False
            tags: list[str] = []
            for er in results:
                for h in er.hits:
                    ex = h.extra or {}
                    if ex.get("has_ai_watermark"):
                        has_wm = True
                    for t in ex.get("fallback_jm_tags") or []:
                        s = str(t or "").strip()
                        if s and s not in tags:
                            tags.append(s)
            return has_wm, tags

        async def _pipeline() -> None:
            try:
                jm_search_cache: dict[str, list[dict[str, Any]]] = {}
                jm_detail_cache: dict[str, dict[str, Any] | None] = {}

                async def _on_engine(res: EngineResult) -> None:
                    job.emit("engine_done", res.model_dump())

                if run_engines is not run_upstream_engines:
                    job.emit("stage", {"stage": "upstream", "message": "正在并发查询外站识图引擎..."})
                    engine_results = await run_engines(
                        search_bytes,
                        cfg,
                        enabled_engines=enabled_engines,
                        on_engine_done=_on_engine,
                    )
                    job.emit("stage", {"stage": "clues", "message": "正在提炼核心书名、画师与繁简线索..."})
                    auto_queries, all_clues = extract_clues_from_engine_results(engine_results)
                    auto_queries, all_clues = _inject_hint_clue(auto_queries, all_clues)
                    job.emit(
                        "clues_ready",
                        {
                            "wave": 1,
                            "auto_queries": [c.model_dump() for c in auto_queries],
                            "clues": [c.model_dump() for c in all_clues],
                        },
                    )
                    all_hits = [hit for res in engine_results if res.status == "ok" for hit in res.hits]
                    jm_candidates: list[JmCandidate] = []
                    if auto_queries:
                        job.emit("stage", {"stage": "jm", "message": f"正在使用 {len(auto_queries)} 组线索反查禁漫站内..."})
                        fav_ids = store.favorite_ids()
                        jm_candidates = await match_clues_to_jm(
                            auto_queries=auto_queries,
                            all_clues=all_clues,
                            hits=all_hits,
                            jm_client=jm,
                            cfg=cfg,
                            favorite_ids=fav_ids,
                            query_image_sig=query_sig,
                            search_cache=jm_search_cache,
                            detail_cache=jm_detail_cache,
                            query_img=trimmed_img,
                        )
                    else:
                        job.emit("stage", {"stage": "jm", "message": "未提取到可用标题或画师线索，跳过站内反查"})
                    jm_candidates = _apply_grouping(jm_candidates)
                    job.emit("jm_done", {"wave": 1, "is_final": True, "candidates": [c.model_dump() for c in jm_candidates]})
                else:
                    job.emit("stage", {"stage": "upstream", "message": "第 1 波：并发查询视觉引擎、本地 OCR 与 VLM..."})
                    w1_subset = ENGINE_ORDER if effective_mode == "fast" else WAVE1_ENGINES
                    w1_results = await run_upstream_engines(
                        search_bytes,
                        cfg,
                        enabled_engines=enabled_engines,
                        on_engine_done=_on_engine,
                        ocr_image_bytes=ocr_bytes,
                        engine_subset=w1_subset,
                    )

                    job.emit("stage", {"stage": "clues", "message": "第 1 波：跨站日文原名还原与线索提炼..."})
                    w1_raw_hits = [h for r in w1_results if r.status == "ok" for h in r.hits]
                    w1_bridge_hits = await resolve_cross_site_metadata(w1_raw_hits, cfg)
                    merged_results = (
                        merge_engine_results(
                            w1_results,
                            [EngineResult(engine="ehentai", status="ok", hits=w1_bridge_hits)],
                        )
                        if w1_bridge_hits
                        else w1_results
                    )
                    if w1_bridge_hits:
                        for er in merged_results:
                            if er.engine == "ehentai":
                                job.emit("engine_done", er.model_dump())

                    auto_q1, all_clues1 = extract_clues_from_engine_results(merged_results, max_auto_queries=6)
                    auto_q1, all_clues1 = _inject_hint_clue(auto_q1, all_clues1)
                    job.ocr_lines = _extract_ocr_dialogue_lines(merged_results, all_clues1)
                    job.emit(
                        "clues_ready",
                        {
                            "wave": 1,
                            "auto_queries": [c.model_dump() for c in auto_q1],
                            "clues": [c.model_dump() for c in all_clues1],
                        },
                    )

                    w1_all_hits = [h for r in merged_results if r.status == "ok" for h in r.hits]
                    fav_ids = store.favorite_ids()
                    has_wm, vlm_tags1 = _extract_vlm_extras(merged_results)

                    jm_candidates1: list[JmCandidate] = []
                    if auto_q1 or (effective_mode == "fast" and vlm_tags1):
                        job.emit("stage", {"stage": "jm", "message": f"第 1 波：使用 {len(auto_q1)} 组线索反查禁漫并扩散画师目录..."})
                        jm_candidates1 = await match_clues_to_jm(
                            auto_queries=auto_q1,
                            all_clues=all_clues1,
                            hits=w1_all_hits,
                            jm_client=jm,
                            cfg=cfg,
                            favorite_ids=fav_ids,
                            query_image_sig=query_sig,
                            expand_authors=True,
                            fallback_tag_queries=vlm_tags1 if effective_mode == "fast" else None,
                            search_cache=jm_search_cache,
                            detail_cache=jm_detail_cache,
                            query_img=trimmed_img,
                        )
                    display_w1 = _apply_grouping(jm_candidates1)
                    job.emit(
                        "jm_done",
                        {
                            "wave": 1,
                            "is_final": (effective_mode == "fast"),
                            "candidates": [c.model_dump() for c in display_w1],
                        },
                    )

                    engine_results = merged_results
                    all_clues = all_clues1
                    all_hits = w1_all_hits
                    jm_candidates = display_w1

                    if effective_mode == "deep":
                        early_verified = False
                        if cfg.enable_page_verify and _is_wave1_high_confidence(display_w1) and hasattr(jm, "fetch_page_image"):
                            job.emit(
                                "stage",
                                {
                                    "stage": "verify",
                                    "message": "第 1 波已高置信命中，正在对 Top 候选快速内页实锤...",
                                },
                            )
                            early_cfg = cfg.model_copy(
                                update={
                                    "page_verify_top_n": min(2, len(display_w1)),
                                    "page_verify_budget_sec": min(22, int(cfg.page_verify_budget_sec)),
                                }
                            )

                            async def _on_early_verify_progress(prog: dict[str, Any]) -> None:
                                job.emit("verify_progress", prog)

                            early_checked = await verify_candidates_pages(
                                candidates=display_w1,
                                query_img=trimmed_img,
                                query_ocr_lines=job.ocr_lines,
                                jm_client=jm,
                                cfg=early_cfg,
                                thumbs_dir=resolved_thumbs,
                                job_id=job_id,
                                on_progress=_on_early_verify_progress,
                            )
                            if any(c.page_match and c.page_match.verified for c in early_checked):
                                jm_candidates = _apply_grouping(early_checked)
                                early_verified = True
                                job.emit(
                                    "jm_done",
                                    {
                                        "wave": 3,
                                        "is_final": True,
                                        "candidates": [c.model_dump() for c in jm_candidates],
                                    },
                                )

                        if not early_verified:
                            has_w1_strong = any((not c.is_fallback) and c.score >= 90.0 for c in display_w1)
                            job.emit(
                                "stage",
                                {
                                    "stage": "deep",
                                    "message": f"第 1 波已返回 {len(display_w1)} 条，启动第 2 波 Google Lens / 多分格 / VLM 深度冗余扩搜...",
                                },
                            )

                            dialogue_phrases = (
                                select_rare_dialogue_queries(engine_results, max_queries=2)
                                if (
                                    not has_w1_strong
                                    and enabled_engines.get("ocr", False)
                                    and enabled_engines.get("bing", False)
                                )
                                else []
                            )
                            deep_coro = run_deep_expansion(
                                trimmed_img,
                                cfg,
                                enabled_engines=enabled_engines,
                                on_engine_done=_on_engine,
                                has_ai_watermark=has_wm,
                                text_boxes=get_cached_ocr_text_boxes(ocr_bytes),
                                has_strong_w1=has_w1_strong,
                            )
                            if dialogue_phrases:
                                deep_results, dialogue_res = await asyncio.gather(
                                    deep_coro,
                                    search_dialogue_web(dialogue_phrases, cfg),
                                )
                                if dialogue_res.status == "ok" and dialogue_res.hits:
                                    deep_results = [*deep_results, dialogue_res]
                            else:
                                deep_results = await deep_coro

                            w2_new_hits = [h for r in deep_results if r.status == "ok" for h in r.hits]
                            w2_bridge_hits = await resolve_cross_site_metadata(w2_new_hits, cfg)

                            extra_to_merge = list(deep_results)
                            if w2_bridge_hits:
                                extra_to_merge.append(EngineResult(engine="ehentai", status="ok", hits=w2_bridge_hits))

                            before_counts = {er.engine: len(er.hits) for er in engine_results}
                            engine_results = merge_engine_results(engine_results, extra_to_merge)

                            has_w2_new = bool(w2_new_hits or w2_bridge_hits)
                            vlm_w1_timed_out = any(
                                er.engine == "vlm"
                                and er.status == "error"
                                and "超时" in (er.error_message or "")
                                for er in engine_results
                            )
                            vlm_tags2: list[str] = []
                            if (
                                enabled_engines.get("vlm", False)
                                and not vlm_w1_timed_out
                                and ((not has_w1_strong) or has_w2_new)
                            ):
                                merged_all_hits = [h for r in engine_results if r.status == "ok" for h in r.hits]
                                vlm_synth_hits, vlm_tags2 = await synthesize_clues_with_vlm(
                                    search_bytes,
                                    _select_hits_for_vlm_synthesis(merged_all_hits),
                                    cfg,
                                )
                                if vlm_synth_hits:
                                    engine_results = merge_engine_results(
                                        engine_results,
                                        [EngineResult(engine="vlm", status="ok", hits=vlm_synth_hits)],
                                    )

                            for er in engine_results:
                                if er.engine in ("yandex", "bing", "baidu", "vlm", "ehentai") and len(er.hits) > before_counts.get(er.engine, 0):
                                    job.emit("engine_done", er.model_dump())

                            auto_q2, all_clues = extract_clues_from_engine_results(engine_results, max_auto_queries=10)
                            auto_q2, all_clues = _inject_hint_clue(auto_q2, all_clues)

                            # JM's index holds Chinese/Japanese titles only, so a romaji,
                            # English, or Cyrillic title can never match however accurate
                            # it is. The VLM text channel can restore the Japanese original
                            # (its image channel is refused by content moderation).
                            _foreign_titles = [
                                c.query
                                for c in auto_q2
                                if c.query
                                and _is_foreign_title(c.query)
                                and (
                                    c.kind in ("title", "title_tw", "title_cn", "author_title")
                                    or (c.kind == "author" and _is_cyrillic_title(c.query))
                                )
                            ]
                            if _foreign_titles:
                                _has_cyrillic_source = any(_is_cyrillic_title(q) for q in _foreign_titles)
                                for _t in await transliterate_latin_titles(_foreign_titles, cfg):
                                    if all(_t.casefold() != c.query.casefold() for c in auto_q2):
                                        auto_q2.append(
                                            ExtractedClue(
                                                query=_t,
                                                kind="title",
                                                weight=1.25,
                                                source_engine="vlm",
                                                label="外文原名还原",
                                            )
                                        )
                                    if all(_t.casefold() != c.query.casefold() for c in all_clues):
                                        all_clues.append(
                                            ExtractedClue(
                                                query=_t,
                                                kind="title",
                                                weight=1.25,
                                                source_engine="vlm",
                                                label="外文原名还原",
                                            )
                                        )
                                    if _has_cyrillic_source:
                                        _toks = [
                                            tok
                                            for tok in re.split(r"[\s『「【(\-–—:：]+", _t)
                                            if tok.strip()
                                        ]
                                        _cand_tok = (
                                            _toks[0]
                                            if len(_toks) >= 2
                                            else (_t if len(_t) <= 8 else "")
                                        )
                                        tok0 = _cand_tok.strip(" -–—.,!?~·•[]()【】「」『』")
                                        if (
                                            2 <= len(tok0) <= 10
                                            and re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", tok0)
                                            and not tok0.endswith(("話", "话", "巻", "卷", "編", "篇"))
                                        ):
                                            if all(
                                                not (c.kind == "author" and c.query.casefold() == tok0.casefold())
                                                for c in all_clues
                                            ):
                                                all_clues.append(
                                                    ExtractedClue(
                                                        query=tok0,
                                                        kind="author",
                                                        weight=0.95,
                                                        source_engine="vlm",
                                                        label="俄文画师还原",
                                                    )
                                                )
                                            if tok0.casefold() != _t.casefold() and all(
                                                tok0.casefold() != c.query.casefold() for c in auto_q2
                                            ):
                                                auto_q2.append(
                                                    ExtractedClue(
                                                        query=tok0,
                                                        kind="author",
                                                        weight=0.95,
                                                        source_engine="vlm",
                                                        label="俄文画师还原",
                                                    )
                                                )

                            job.ocr_lines = _extract_ocr_dialogue_lines(engine_results, all_clues)
                            job.emit(
                                "clues_ready",
                                {
                                    "wave": 2,
                                    "auto_queries": [c.model_dump() for c in auto_q2],
                                    "clues": [c.model_dump() for c in all_clues],
                                },
                            )

                            all_hits = [h for r in engine_results if r.status == "ok" for h in r.hits]
                            all_fb_tags: list[str] = []
                            for t in [*vlm_tags1, *vlm_tags2]:
                                if t and t not in all_fb_tags:
                                    all_fb_tags.append(t)

                            raw_w2: list[JmCandidate] = list(jm_candidates1)
                            if auto_q2 or all_fb_tags:
                                job.emit("stage", {"stage": "jm", "message": f"第 2 波：使用 {len(auto_q2)} 组综合线索精排重算..."})
                                raw_w2 = await match_clues_to_jm(
                                    auto_queries=auto_q2,
                                    all_clues=all_clues,
                                    hits=all_hits,
                                    jm_client=jm,
                                    cfg=cfg,
                                    favorite_ids=fav_ids,
                                    query_image_sig=query_sig,
                                    expand_authors=True,
                                    fallback_tag_queries=all_fb_tags[:3],
                                    search_cache=jm_search_cache,
                                    detail_cache=jm_detail_cache,
                                    query_img=trimmed_img,
                                )
                            jm_candidates = _apply_grouping(raw_w2)
                            will_verify = bool(cfg.enable_page_verify and jm_candidates)
                            job.emit(
                                "jm_done",
                                {
                                    "wave": 2,
                                    "is_final": not will_verify,
                                    "candidates": [c.model_dump() for c in jm_candidates],
                                },
                            )

                            async def _on_verify_progress(prog: dict[str, Any]) -> None:
                                job.emit("verify_progress", prog)

                            if will_verify:
                                job.emit(
                                    "stage",
                                    {
                                        "stage": "verify",
                                        "message": "第 3 波：正在抽检 Top 候选本子内页进行视觉实锤比对...",
                                    },
                                )

                                verified_cands = await verify_candidates_pages(
                                    candidates=jm_candidates,
                                    query_img=trimmed_img,
                                    query_ocr_lines=job.ocr_lines,
                                    jm_client=jm,
                                    cfg=cfg,
                                    thumbs_dir=resolved_thumbs,
                                    job_id=job_id,
                                    on_progress=_on_verify_progress,
                                )
                                jm_candidates = _apply_grouping(verified_cands)
                                job.emit(
                                    "jm_done",
                                    {
                                        "wave": 3,
                                        "is_final": True,
                                        "candidates": [c.model_dump() for c in jm_candidates],
                                    },
                                )

                            if (
                                cfg.enable_page_verify
                                and hasattr(jm, "fetch_page_image")
                                and not any(c.page_match and c.page_match.verified for c in jm_candidates)
                            ):
                                creator_leads = collect_niche_creator_leads(
                                    all_clues,
                                    all_hits,
                                    jm_candidates,
                                    hint_author=clean_hint,
                                    max_creators=3,
                                )
                                if creator_leads:
                                    scanned_ids = {c.album_id for c in jm_candidates} | {
                                        a.album_id for c in jm_candidates for a in c.alt_versions
                                    }
                                    niche_cands = await expand_niche_author_candidates(
                                        creator_leads,
                                        scanned_ids,
                                        jm,
                                        cfg,
                                        favorite_ids=fav_ids,
                                        search_cache=jm_search_cache,
                                        max_per_creator=12,
                                        max_total=12,
                                        hint_author=clean_hint,
                                    )
                                    if niche_cands:
                                        job.emit(
                                            "stage",
                                            {
                                                "stage": "verify",
                                                "message": f"常规候选未实锤，按画师顺藤摸瓜比对 {len(niche_cands)} 部关联作品...",
                                            },
                                        )
                                        niche_cfg = cfg.model_copy(
                                            update={
                                                "page_verify_top_n": min(4, len(niche_cands)),
                                                "page_verify_budget_sec": min(
                                                    18, max(10, int(cfg.page_verify_budget_sec * 0.20))
                                                ),
                                            }
                                        )
                                        checked_niche = await verify_candidates_pages(
                                            candidates=niche_cands,
                                            query_img=trimmed_img,
                                            query_ocr_lines=job.ocr_lines,
                                            jm_client=jm,
                                            cfg=niche_cfg,
                                            thumbs_dir=resolved_thumbs,
                                            job_id=job_id,
                                            on_progress=_on_verify_progress,
                                        )
                                        verified_niche = [
                                            c for c in checked_niche if c.page_match and c.page_match.verified
                                        ]
                                        for vc in verified_niche:
                                            if "画师顺藤摸瓜实锤" not in vc.match_reasons:
                                                vc.match_reasons.append("画师顺藤摸瓜实锤")
                                        if verified_niche or clean_hint:
                                            additions = verified_niche if verified_niche else checked_niche[:6]
                                            merged_cands = list(jm_candidates)
                                            existing_aid_set = {c.album_id for c in merged_cands}
                                            for nc in additions:
                                                if nc.album_id not in existing_aid_set:
                                                    merged_cands.append(nc)
                                                    existing_aid_set.add(nc.album_id)
                                            jm_candidates = _apply_grouping(merged_cands)
                                            job.emit(
                                                "jm_done",
                                                {
                                                    "wave": 3,
                                                    "is_final": True,
                                                    "candidates": [c.model_dump() for c in jm_candidates],
                                                },
                                            )

                created_at = utc_now_iso()
                payload = SearchPayload(
                    job_id=job_id,
                    history_id=job_id,
                    created_at=created_at,
                    thumb_path=thumb_filename,
                    source_label=final_label,
                    crop=crop_box,
                    engine_results=engine_results,
                    clues=all_clues,
                    jm_candidates=jm_candidates,
                )
                top_cand = jm_candidates[0] if jm_candidates else None
                store.save_history(
                    history_id=job_id,
                    thumb_filename=thumb_filename,
                    source_label=final_label,
                    crop_info=crop_box,
                    top_jm_id=top_cand.album_id if top_cand else None,
                    top_jm_title=top_cand.title if top_cand else None,
                    jm_count=len(jm_candidates),
                    upstream_count=len(all_hits),
                    payload=payload.model_dump(),
                    created_at=created_at,
                )
                job.payload = payload
                job.emit("complete", payload.model_dump())
            except Exception as exc:
                job.emit("error", {"message": f"搜索流程异常: {exc}"})
            finally:
                job.finish()

        asyncio.create_task(_pipeline())
        return {
            "job_id": job_id,
            "thumb_url": f"/api/thumb/{thumb_filename}",
            "width": img.size[0],
            "height": img.size[1],
        }

    @app.get("/api/search/stream/{job_id}")
    async def stream_search(job_id: str) -> StreamingResponse:
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="搜索任务不存在或已过期")

        async def _event_generator():
            snapshot, q, done = job.subscribe()
            try:
                for event_name, data in snapshot:
                    yield f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if done:
                    return
                while True:
                    item = await q.get()
                    if item is None:
                        break
                    event_name, data = item
                    yield f"event: {event_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            finally:
                if q in job.subscribers:
                    job.subscribers.remove(q)

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/jm/search")
    async def manual_jm_search(body: JmManualSearchRequest) -> dict[str, Any]:
        cfg = cfg_mgr.load()
        q = body.query.strip()
        try:
            raw_items = await asyncio.wait_for(
                jm.search(q, cfg, page=body.page),
                timeout=max(12, cfg.request_timeout),
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"禁漫站内搜索失败: {exc}") from exc

        candidates = rank_manual_jm_results(q, raw_items, cfg, favorite_ids=store.favorite_ids())
        return {"query": q, "candidates": [c.model_dump() for c in candidates]}

    def _load_verify_inputs_sync(
        job_id: str,
        thumb_filename: str,
    ) -> tuple[bytes, list[str], dict[str, Any] | None]:
        rec = store.get_history(job_id) if job_id else None
        ocr_lines: list[str] = []
        tname = (thumb_filename or "").strip()
        if rec:
            if not tname:
                tname = str(rec.get("thumb_path") or "").strip()
            payload = rec.get("payload") or {}
            ocr_lines = [
                str(c.get("query") or "")
                for c in payload.get("clues", [])
                if c.get("source_engine") == "ocr" and len(str(c.get("query") or "")) >= 4
            ]
        target = _resolve_safe_thumb_file(tname)
        q_bytes = target.read_bytes() if target else b""
        return q_bytes, ocr_lines, rec

    def _persist_verify_update_sync(
        rec: dict[str, Any],
        aid: str,
        info: Any,
        should_group: bool,
    ) -> list[JmCandidate] | None:
        payload = rec.get("payload") or {}
        raw_cands = [JmCandidate.model_validate(c) for c in payload.get("jm_candidates", [])]
        updated = False
        for cand in raw_cands:
            if cand.album_id == aid:
                apply_page_match_to_candidate(cand, info)
                updated = True
            else:
                for alt in cand.alt_versions:
                    if alt.album_id == aid:
                        apply_page_match_to_candidate(alt, info)
                        updated = True
        if not updated:
            return None
        if should_group:
            raw_cands = group_candidate_versions(raw_cands)
        payload["jm_candidates"] = [c.model_dump() for c in raw_cands]
        top_cand = raw_cands[0] if raw_cands else None
        store.save_history(
            history_id=rec["id"],
            thumb_filename=rec["thumb_path"],
            source_label=rec["source_label"] or "",
            crop_info=rec["crop"],
            top_jm_id=top_cand.album_id if top_cand else None,
            top_jm_title=top_cand.title if top_cand else None,
            jm_count=len(raw_cands),
            upstream_count=rec["upstream_count"],
            payload=payload,
            created_at=rec["created_at"],
        )
        return raw_cands

    @app.post("/api/jm/verify-album")
    async def verify_jm_album(body: JmVerifyAlbumRequest) -> dict[str, Any]:
        aid = body.album_id.strip()
        if not aid.isdigit():
            raise HTTPException(status_code=400, detail="无效的禁漫车牌号")

        cfg = cfg_mgr.load()
        q_bytes = b""
        ocr_lines: list[str] = []
        rec: dict[str, Any] | None = None
        job = jobs.get(body.job_id) if body.job_id else None
        if job and job.query_bytes:
            q_bytes = job.query_bytes
            ocr_lines = list(job.ocr_lines)
        else:
            q_bytes, ocr_lines, rec = await asyncio.wait_for(
                asyncio.to_thread(_load_verify_inputs_sync, body.job_id, body.thumb_filename),
                timeout=10.0,
            )

        if not q_bytes:
            raise HTTPException(status_code=404, detail="找不到待比对的原搜索截图，请先执行一次搜图")

        def _prep_query_sync() -> tuple[Any, Any]:
            img = load_image_from_bytes(q_bytes)
            return img, prepare_query_features(img, ocr_lines)

        query_img, qfeat = await asyncio.wait_for(asyncio.to_thread(_prep_query_sync), timeout=12.0)
        deadline = time.monotonic() + max(45.0, float(cfg.page_verify_budget_sec) * 1.5)
        info, _ = await verify_single_album(
            album_id=aid,
            query_img=query_img,
            qfeat=qfeat,
            jm_client=jm,
            cfg=cfg,
            thumbs_dir=resolved_thumbs,
            job_id=body.job_id or "manual",
            mode="full" if body.full_scan else "auto",
            deadline=deadline,
        )

        updated_cands: list[JmCandidate] | None = None
        if body.job_id:
            if rec is None:
                rec = await asyncio.to_thread(store.get_history, body.job_id)
            if rec:
                updated_cands = await asyncio.to_thread(
                    _persist_verify_update_sync,
                    rec,
                    aid,
                    info,
                    cfg.group_alt_versions,
                )
            if updated_cands is not None and job and job.payload is not None:
                job.payload.jm_candidates = updated_cands

        resp: dict[str, Any] = {"album_id": aid, "page_match": info.model_dump()}
        if updated_cands is not None:
            resp["candidates"] = [c.model_dump() for c in updated_cands]
        return resp

    @app.get("/api/jm/cover/{album_id}")
    async def get_jm_cover(album_id: str) -> FileResponse:
        if not album_id.isdigit():
            raise HTTPException(status_code=400, detail="无效的禁漫车牌号")
        cfg = cfg_mgr.load()
        try:
            cover_path = await jm.get_cover_path(album_id, cfg)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"获取封面失败: {exc}") from exc
        return FileResponse(
            cover_path,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/proxy/image")
    async def proxy_image(url: str = Query(..., min_length=8, max_length=2000)) -> Response:
        clean_url = url.strip()
        if not is_safe_public_http_url(clean_url):
            raise HTTPException(status_code=400, detail="不允许代理本地或非 HTTP(S) 地址")

        cache_key = uuid.uuid5(uuid.NAMESPACE_URL, clean_url).hex
        cache_file = proxy_img_cache_dir / f"{cache_key}.bin"
        meta_file = proxy_img_cache_dir / f"{cache_key}.type"
        if cache_file.is_file() and meta_file.is_file():
            ctype = meta_file.read_text(encoding="utf-8").strip() or "image/jpeg"
            return Response(
                content=cache_file.read_bytes(),
                media_type=ctype,
                headers={"Cache-Control": "public, max-age=86400"},
            )

        cfg = cfg_mgr.load()
        try:
            raw = await download_image_url(
                clean_url,
                proxy=cfg.resolve_proxy(),
                timeout=min(15, cfg.request_timeout),
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"代理图片获取失败: {exc}") from exc

        ctype = "image/jpeg"
        if raw[:8].startswith(b"\x89PNG"):
            ctype = "image/png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ctype = "image/webp"
        elif raw[:6] in (b"GIF87a", b"GIF89a"):
            ctype = "image/gif"

        try:
            cache_file.write_bytes(raw)
            meta_file.write_text(ctype, encoding="utf-8")
            _prune_proxy_cache(proxy_img_cache_dir, max_entries=300)
        except OSError:
            pass

        return Response(
            content=raw,
            media_type=ctype,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/api/thumb/{filename}")
    async def get_thumb(filename: str) -> FileResponse:
        if not SAFE_THUMB_RE.match(filename):
            raise HTTPException(status_code=400, detail="非法缩略图文件名")
        target = _resolve_safe_thumb_file(filename)
        if not target:
            raise HTTPException(status_code=404, detail="缩略图不存在")
        return FileResponse(target, media_type="image/jpeg")

    @app.get("/api/history")
    async def list_history(limit: int = Query(default=60, ge=1, le=200)) -> dict[str, Any]:
        return {"items": store.list_history(limit=limit)}

    @app.get("/api/history/{history_id}")
    async def get_history_detail(history_id: str) -> dict[str, Any]:
        record = store.get_history(history_id)
        if not record:
            raise HTTPException(status_code=404, detail="历史记录不存在")
        # Refresh favorite flags on stored JM candidates
        fav_ids = store.favorite_ids()
        payload = record.get("payload") or {}
        for cand in payload.get("jm_candidates", []):
            cand["is_favorite"] = str(cand.get("album_id", "")) in fav_ids
        return record

    @app.delete("/api/history/{history_id}")
    async def delete_history_item(history_id: str) -> dict[str, Any]:
        ok = store.delete_history(history_id)
        if not ok:
            raise HTTPException(status_code=404, detail="历史记录不存在")
        return {"deleted": True}

    @app.delete("/api/history")
    async def clear_history_all() -> dict[str, Any]:
        count = store.clear_history()
        return {"deleted_count": count}

    @app.get("/api/favorites")
    async def list_favorites() -> dict[str, Any]:
        cfg = cfg_mgr.load()
        items = store.list_favorites()
        for item in items:
            aid = item["album_id"]
            item["cover_url"] = f"/api/jm/cover/{aid}"
            item["web_url"] = build_jm_web_url(aid, cfg)
        return {"items": items}

    @app.post("/api/favorites")
    async def save_favorite(body: FavoriteCreateRequest) -> dict[str, Any]:
        cfg = cfg_mgr.load()
        aid = body.album_id.strip()
        cover_local = f"jm_{aid}.jpg" if (resolved_thumbs / f"jm_{aid}.jpg").is_file() else ""
        saved = store.upsert_favorite(
            album_id=aid,
            title=body.title.strip(),
            author=body.author.strip(),
            category=body.category.strip(),
            tags=body.tags,
            cover_local=cover_local,
            note=body.note.strip(),
        )
        saved["cover_url"] = f"/api/jm/cover/{aid}"
        saved["web_url"] = build_jm_web_url(aid, cfg)
        return saved

    @app.delete("/api/favorites/{album_id}")
    async def delete_favorite(album_id: str) -> dict[str, Any]:
        ok = store.delete_favorite(album_id)
        if not ok:
            raise HTTPException(status_code=404, detail="收藏记录不存在")
        return {"deleted": True}

    @app.post("/api/open-external")
    async def open_external(body: ExternalUrlRequest) -> dict[str, Any]:
        url = body.url.strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="仅支持打开 HTTP/HTTPS 链接")
        opened = webbrowser.open(url)
        return {"opened": bool(opened), "url": url}

    @app.exception_handler(Exception)
    async def _unhandled_exc(_, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": f"服务器内部错误: {exc}"})

    if resolved_web.is_dir():
        css_dir = resolved_web / "css"
        js_dir = resolved_web / "js"
        if css_dir.is_dir():
            app.mount("/css", StaticFiles(directory=str(css_dir)), name="css")
        if js_dir.is_dir():
            app.mount("/js", StaticFiles(directory=str(js_dir)), name="js")

        @app.get("/")
        async def index_page() -> FileResponse:
            index_file = resolved_web / "index.html"
            if not index_file.is_file():
                raise HTTPException(status_code=404, detail="前端页面缺失")
            return FileResponse(index_file, media_type="text/html")

    return app
