"""Dual-protocol (OpenAI-compatible + Gemini) VLM visual detective & clue synthesizer."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import Any

import httpx

from app.config import AppConfig
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import load_image_from_bytes, prepare_search_image

DEFAULT_VLM_SYSTEM_PROMPT = (
    "You are a manga bibliographic cataloging and OCR indexing assistant for a private digital library. "
    "Your task is strictly factual metadata extraction: identify visible Japanese/Chinese title text, "
    "author/artist names or signatures, source franchise/character names, and neutral visual catalog tags. "
    "Do not describe explicit acts; only return bibliographic metadata as valid JSON."
)
_TRANSLITERATE_SYSTEM_PROMPT = (
    "You are a concise Japanese manga title translator. "
    "Output only one line of Japanese text without explanations."
)

VISUAL_DETECTIVE_PROMPT = """请作为日文漫画/插画书目编目与 OCR 识别助手，观察这张漫画/插画截图，提取可用于检索书目数据库的客观元数据，严格仅输出一个 JSON 对象，不要附加任何解释或 Markdown：
{
  "title_guesses": ["最可能的日文或中文书名（最多2个，无把握留空）"],
  "author_guesses": ["若画风/水印/署名明显可辨识出画师或社团名，填入，否则空数组"],
  "ip_or_fandom": "若为明确二次创作/衍生作品（如 艦これ / 原神 / 碧藍檔案 / Fate 等），填精准作品或IP名，否则空字符串",
  "character_names": ["画面中辨识度高或台词明确提到的角色名（如 電 / シエスタ / 優奈）"],
  "key_dialogue_or_watermarks": ["核心标题文字、特有台词或署名水印文字（忽略时间、电量、页码等界面图标）"],
  "jm_search_queries": ["按精确度排序的 2~4 个最适合直接检索漫画书目库的关键词（优先日文原名/画师/独有角色名，不要太长）"],
  "fallback_jm_tags": ["2~4 个高辨识度繁体视觉分类标签，用于兜底召回，如 女僕 / 獸耳 / 雙馬尾 / 制服 / 眼鏡 / 校園 / AI繪圖"],
  "has_ai_watermark": false
}"""

SYNTHESIZE_PROMPT_TMPL = """你正在汇总多个外站识图引擎（Yandex/Bing/Google Lens/Baidu/SauceNAO/E-Hentai/OCR）返回的结果，为漫画书目数据库精确反查清洗并还原元数据。
已知外站结果摘要：
{hits_text}

请结合画面本身和以上外站标题（重点处理其中的罗马音、英文、俄文、混乱空格、泰文噪点或系列名，将其准确还原成对应的日文原名/汉字原名与画师/社团名），严格仅输出一个 JSON 对象：
{{
  "japanese_titles": ["还原出的精准日文原名/汉字书名（如 魔砲少女シエスタ、冷たい微熱、デコ×デコ）"],
  "traditional_chinese_titles": ["对应的繁体中文书名（如有）"],
  "authors_or_circles": ["还原出的精准画师名或社团名（如 まゃ～吾郎、メツブシ、鉄山かや、Amiyako）"],
  "ip_or_characters": ["相关原作IP或角色名"],
  "fallback_jm_tags": ["2~4 个用于最后兜底召回的繁体标签（如 獸耳 女僕 AI繪圖）"]
}}"""


def _parse_vlm_json(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from VLM text, stripping code fences if needed."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _build_openai_payload(
    model: str,
    prompt: str,
    img_b64: str | None = None,
    system_prompt: str = "",
) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    if img_b64:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"},
            }
        )
    messages: list[dict[str, Any]] = []
    sys_clean = (system_prompt or "").strip()
    if sys_clean:
        messages.append({"role": "system", "content": sys_clean})
    messages.append({"role": "user", "content": content})
    return {
        "model": model or "gpt-4o-mini",
        "messages": messages,
        "temperature": 0.15,
        # Reasoning models bill their chain of thought against this same budget. At
        # 900 the thinking alone sometimes consumed it all, returning an empty
        # content with finish_reason=length, which surfaced as an empty VLM result.
        "max_tokens": 2500,
    }


def _build_gemini_payload(
    prompt: str,
    img_b64: str | None = None,
    system_prompt: str = "",
) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"text": prompt}]
    if img_b64:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": img_b64}})
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.15, "maxOutputTokens": 900},
    }
    sys_clean = (system_prompt or "").strip()
    if sys_clean:
        payload["systemInstruction"] = {"parts": [{"text": sys_clean}]}
    return payload


async def _call_vlm_text(prompt: str, image_bytes: bytes | None, cfg: AppConfig) -> str:
    api_key = cfg.vlm_api_key.strip()
    if not api_key:
        return ""

    img_b64: str | None = None
    if image_bytes:
        try:
            img = load_image_from_bytes(image_bytes)
            compressed = prepare_search_image(img, max_side=1280, quality=86)
        except Exception:
            compressed = image_bytes
        img_b64 = base64.b64encode(compressed).decode("ascii")

    proxy = cfg.resolve_proxy()
    timeout = max(20, min(60, int(cfg.request_timeout)))
    model = (cfg.vlm_model or "").strip() or ("gemini-2.5-flash" if cfg.vlm_provider == "gemini" else "gpt-4o-mini")
    base = (cfg.vlm_base_url or "").strip().rstrip("/")
    sys_prompt = (cfg.vlm_system_prompt or "").strip() or DEFAULT_VLM_SYSTEM_PROMPT

    async with httpx.AsyncClient(proxy=proxy, timeout=timeout, follow_redirects=True) as client:
        if cfg.vlm_provider == "gemini":
            root = base or "https://generativelanguage.googleapis.com/v1beta"
            if "/v1" not in root:
                root = f"{root}/v1beta"
            url = f"{root}/models/{model}:generateContent"
            resp = await client.post(
                url,
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json=_build_gemini_payload(prompt, img_b64, system_prompt=sys_prompt),
            )
            resp.raise_for_status()
            data = resp.json()
            cands = data.get("candidates") or []
            if not cands:
                return ""
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            return "".join(str(p.get("text") or "") for p in parts).strip()

        # OpenAI-compatible protocol
        if not base:
            base = "https://api.openai.com/v1"
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        resp = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=_build_openai_payload(model, prompt, img_b64, system_prompt=sys_prompt),
        )
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content") or "").strip()


def _clean_str_list(val: Any) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        s = str(item or "").strip()
        if s and len(s) >= 2 and s not in out:
            out.append(s)
    return out


async def search_vlm_visual(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Analyze the input image directly using user-configured VLM."""
    start = time.perf_counter()
    if not cfg.vlm_api_key.strip():
        return EngineResult(
            engine="vlm",
            status="skipped",
            elapsed_ms=0,
            hint="未配置 VLM API Key（可在设置中填写后解锁多模态识图）",
        )

    try:
        raw_text = await _call_vlm_text(VISUAL_DETECTIVE_PROMPT, image_bytes, cfg)
        parsed = _parse_vlm_json(raw_text)
        # Moderation refusals come back as prose or an empty body, which parse to {} and
        # silently produce zero hits. Retry once on the fallback model, whose moderation
        # policy may differ, before giving up on this engine.
        if not parsed and cfg.vlm_fallback_model.strip() and cfg.vlm_fallback_model != cfg.vlm_model:
            try:
                fb_cfg = cfg.model_copy(update={"vlm_model": cfg.vlm_fallback_model})
                fb_text = await _call_vlm_text(VISUAL_DETECTIVE_PROMPT, image_bytes, fb_cfg)
                fb_parsed = _parse_vlm_json(fb_text)
                if fb_parsed:
                    raw_text, parsed = fb_text, fb_parsed
            except Exception:
                pass
        elapsed = int((time.perf_counter() - start) * 1000)

        hits: list[UpstreamHit] = []
        authors = _clean_str_list(parsed.get("author_guesses"))
        primary_author = authors[0] if authors else ""
        fallback_tags = _clean_str_list(parsed.get("fallback_jm_tags"))
        has_wm = bool(parsed.get("has_ai_watermark"))
        ip = str(parsed.get("ip_or_fandom") or "").strip()
        chars = _clean_str_list(parsed.get("character_names"))
        shared_extra = {
            "fallback_jm_tags": fallback_tags,
            "has_ai_watermark": has_wm,
            "ip_or_fandom": ip,
            "character_names": chars,
        }

        seen: set[str] = set()
        for t in _clean_str_list(parsed.get("title_guesses")) + _clean_str_list(parsed.get("jm_search_queries")):
            if t.casefold() in seen:
                continue
            seen.add(t.casefold())
            hits.append(
                UpstreamHit(
                    engine="vlm",
                    title=t,
                    author=primary_author,
                    material=ip,
                    characters=", ".join(chars[:3]),
                    similarity=90.0,
                    source_site="VLM 书名/精准线索推理",
                    extra=shared_extra,
                )
            )

        for a in authors:
            if a.casefold() in seen:
                continue
            seen.add(a.casefold())
            hits.append(
                UpstreamHit(
                    engine="vlm",
                    title=a,
                    author=a,
                    similarity=88.0,
                    source_site="VLM 画师识别",
                    extra=shared_extra,
                )
            )

        if ip and chars:
            combo = f"{ip} {chars[0]}"
            if combo.casefold() not in seen:
                seen.add(combo.casefold())
                hits.append(
                    UpstreamHit(
                        engine="vlm",
                        title=combo,
                        material=ip,
                        characters=chars[0],
                        similarity=84.0,
                        source_site="VLM 作品+角色识别",
                        extra=shared_extra,
                    )
                )

        for kw in _clean_str_list(parsed.get("key_dialogue_or_watermarks"))[:3]:
            if kw.casefold() in seen or len(kw) < 2:
                continue
            seen.add(kw.casefold())
            hits.append(
                UpstreamHit(
                    engine="vlm",
                    title=kw,
                    similarity=80.0,
                    source_site="VLM 台词/水印识别",
                    extra=shared_extra,
                )
            )

        if not hits and fallback_tags:
            hits.append(
                UpstreamHit(
                    engine="vlm",
                    title=" ".join(fallback_tags[:3]),
                    similarity=68.0,
                    source_site="VLM 画面特征推测",
                    tags=fallback_tags,
                    extra=shared_extra,
                )
            )

        return EngineResult(
            engine="vlm",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits[:10],
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="vlm",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"VLM 调用失败: {str(exc)[:110]}",
            hint="请检查设置中的 VLM 协议、Base URL、Key 与模型名",
        )


LATIN_TITLE_RE = re.compile(r"^[\x20-\x7e]{15,}$")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_CJK_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _is_latin_title(text: str) -> bool:
    s = (text or "").strip()
    return bool(LATIN_TITLE_RE.match(s)) and any(ch.isalpha() for ch in s)


def _is_cyrillic_title(text: str) -> bool:
    s = (text or "").strip()
    return len(s) >= 6 and len(_CYRILLIC_RE.findall(s)) >= 4 and not _CJK_KANA_RE.search(s)


def _is_foreign_title(text: str) -> bool:
    return _is_latin_title(text) or _is_cyrillic_title(text)


# Splitting keeps each translation request short: sending a full 60-character
# romaji title in one go reliably exceeded the model timeout, while segments
# return in 2-7 seconds and still reconstruct a searchable Japanese query.
_LATIN_SEG_SPLIT_RE = re.compile(r"\s*(?:~|〜|～|\||/|\u2013|\u2014|-{2,})\s*")


def _extract_transliteration_line(txt: str) -> str:
    lines = (txt or "").strip().splitlines()
    val = lines[0].strip() if lines else ""
    # Middle dots break JM's search: クロス・マイ・ハート returns nothing while
    # クロスマイハート hits rank 1.
    val = re.sub(r"[\u30fb\u00b7\u2022\u2219]", "", val)
    low = val.lower()
    if (
        not val
        or len(val) < 2
        or low.startswith(("sorry", "i can", "i cannot", "i'm sorry", "as an ai"))
        or val.startswith(("抱歉", "对不起", "我无法", "无法"))
        or val.isascii()
        or not _CJK_KANA_RE.search(val)
    ):
        return ""
    return val


async def _translate_title_segment(segment: str, cfg: AppConfig) -> str:
    """Single-segment romaji/English/Cyrillic -> Japanese restoration. Returns "" on any failure."""
    prompt = (
        "把下面的罗马音/英文/俄文漫画书名或作者名还原成对应的日文原名"
        "（优先日文汉字原名而非片假名音译），只输出一行日文，不要解释："
        + segment
    )
    tr_cfg = cfg.model_copy(update={"vlm_system_prompt": _TRANSLITERATE_SYSTEM_PROMPT})
    try:
        txt = await asyncio.wait_for(_call_vlm_text(prompt, None, tr_cfg), timeout=10.0)
    except Exception:
        txt = ""
    val = _extract_transliteration_line(txt)
    if not val and cfg.vlm_fallback_model.strip() and cfg.vlm_fallback_model != cfg.vlm_model:
        try:
            fb_cfg = tr_cfg.model_copy(update={"vlm_model": cfg.vlm_fallback_model})
            fb_txt = await asyncio.wait_for(_call_vlm_text(prompt, None, fb_cfg), timeout=16.0)
            val = _extract_transliteration_line(fb_txt)
        except Exception:
            val = ""
    return val


async def _transliterate_single_title(text: str, cfg: AppConfig, *, seg_timeout: float = 24.0) -> str:
    segments = [s.strip() for s in _LATIN_SEG_SPLIT_RE.split(text) if s.strip()]
    if len(segments) <= 1:
        tok_cap = 5 if _is_cyrillic_title(text) else 3
        segments = [s for s in text.split() if s][:tok_cap]
        segments = [" ".join(segments)] if segments else []
    segs = [s for s in segments[:3] if len(s) >= 3]
    if not segs:
        return ""
    seg_tasks = [asyncio.create_task(_translate_title_segment(s, cfg)) for s in segs]
    done, pending = await asyncio.wait(seg_tasks, timeout=seg_timeout)
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    pieces: list[str] = []
    for t in seg_tasks:
        if t in done and not t.cancelled():
            try:
                val = t.result()
                if val:
                    pieces.append(val)
            except Exception:
                pass
    return " ".join(pieces) if pieces else ""


async def transliterate_latin_titles(texts: list[str], cfg: AppConfig) -> list[str]:
    """Restore romaji/English/Cyrillic titles into Japanese via the text-only VLM channel.

    The image channel is refused by content moderation, but plain text translation of
    a title passes. JM stores Chinese/Japanese titles only, so a foreign title can
    never match no matter how accurate it is.

    Titles and segments run concurrently under a shared 28s budget so slow fallback
    endpoints finish cleanly without discarding already-completed title segments.
    """
    if not cfg.vlm_api_key.strip():
        return []

    qualified = [t for t in ((raw or "").strip() for raw in texts) if _is_foreign_title(t)][:2]
    if not qualified:
        return []

    tasks = [asyncio.create_task(_transliterate_single_title(text, cfg)) for text in qualified]
    done, pending = await asyncio.wait(tasks, timeout=28.0)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    out: list[str] = []
    for task in tasks:
        if task in done and not task.cancelled():
            try:
                res = task.result()
                if res:
                    out.append(res)
            except Exception:
                pass
    return out


async def synthesize_clues_with_vlm(
    image_bytes: bytes,
    raw_hits: list[UpstreamHit],
    cfg: AppConfig,
) -> tuple[list[UpstreamHit], list[str]]:
    """Use VLM to normalize multi-engine Romaji/English hits into JP titles, authors, and fallback tags."""
    if not cfg.vlm_api_key.strip() or not raw_hits:
        return [], []

    lines: list[str] = []
    for h in raw_hits[:25]:
        t = (h.title_jp or h.title or "").strip()
        if not t:
            continue
        extra_bits = []
        if h.author:
            extra_bits.append(f"author={h.author}")
        if h.url:
            extra_bits.append(h.url[:65])
        lines.append(f"[{h.engine}] {t}" + (f" ({', '.join(extra_bits)})" if extra_bits else ""))
    if not lines:
        return [], []

    prompt = SYNTHESIZE_PROMPT_TMPL.format(hits_text="\n".join(lines))
    t0 = time.perf_counter()
    parsed: dict[str, Any] = {}
    try:
        raw_text = await asyncio.wait_for(_call_vlm_text(prompt, image_bytes, cfg), timeout=14.0)
        parsed = _parse_vlm_json(raw_text)
    except Exception:
        parsed = {}
    if not parsed and cfg.vlm_fallback_model.strip() and cfg.vlm_fallback_model != cfg.vlm_model:
        rem = 26.0 - (time.perf_counter() - t0)
        if rem >= 8.0:
            try:
                fb_cfg = cfg.model_copy(update={"vlm_model": cfg.vlm_fallback_model})
                fb_text = await asyncio.wait_for(
                    _call_vlm_text(prompt, image_bytes, fb_cfg),
                    timeout=min(18.0, rem),
                )
                parsed = _parse_vlm_json(fb_text)
            except Exception:
                parsed = {}
    if not parsed:
        return [], []

    authors = _clean_str_list(parsed.get("authors_or_circles"))
    primary_author = authors[0] if authors else ""
    fallback_tags = _clean_str_list(parsed.get("fallback_jm_tags"))

    out_hits: list[UpstreamHit] = []
    seen: set[str] = set()
    for t in _clean_str_list(parsed.get("japanese_titles")) + _clean_str_list(parsed.get("traditional_chinese_titles")):
        if t.casefold() in seen:
            continue
        seen.add(t.casefold())
        out_hits.append(
            UpstreamHit(
                engine="vlm",
                title=t,
                title_jp=t,
                author=primary_author,
                similarity=93.0,
                source_site="VLM 跨引擎原名归并",
                extra={"fallback_jm_tags": fallback_tags, "vlm_synthesized": True},
            )
        )

    for a in authors:
        if a.casefold() in seen:
            continue
        seen.add(a.casefold())
        out_hits.append(
            UpstreamHit(
                engine="vlm",
                title=a,
                author=a,
                similarity=90.0,
                source_site="VLM 跨引擎画师归并",
                extra={"vlm_synthesized": True},
            )
        )

    return out_hits, fallback_tags


async def test_vlm_connection(cfg: AppConfig) -> dict[str, Any]:
    """Quick connectivity check for configured VLM endpoint."""
    t0 = time.perf_counter()
    if not cfg.vlm_api_key.strip():
        return {"ok": False, "latency_ms": 0, "message": "未填写 VLM API Key"}
    try:
        txt = await _call_vlm_text('Reply ONLY with JSON {"ok": true}.', None, cfg)
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": bool(txt), "latency_ms": ms, "message": f"响应正常 ({cfg.vlm_provider}/{cfg.vlm_model})"}
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "latency_ms": ms, "message": str(exc)[:120]}


async def verify_page_pair_with_vlm(composite_bytes: bytes, cfg: AppConfig) -> tuple[bool, float, str]:
    """Ask VLM to confirm whether left query panel and right comic page come from the same page."""
    if not cfg.vlm_api_key.strip():
        return False, 0.0, ""
    prompt = (
        "左图是用户待查的漫画截图（可能是裁切分格、AI微调、或不同语种汉化版），"
        "右图是从候选禁漫本子内页取出的完整页面。"
        "请判断左右两图是否来自同一页漫画/同一场景（允许气泡翻译文字、画质压缩或局部裁切差异）。"
        '仅输出严格 JSON：{"same_page": true/false, "confidence": 0-100整数, "reason": "简短中文理由"}'
    )
    try:
        raw_text = await _call_vlm_text(prompt, composite_bytes, cfg)
        parsed = _parse_vlm_json(raw_text)
        same = bool(parsed.get("same_page"))
        conf = float(parsed.get("confidence") or 0.0)
        reason = str(parsed.get("reason") or "").strip()[:80]
        return same and conf >= 80.0, min(98.0, conf), reason
    except Exception:
        return False, 0.0, ""
