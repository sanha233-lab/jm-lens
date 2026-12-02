"""Offline manga OCR reverse-clue engine powered by rapidocr-onnxruntime."""

from __future__ import annotations

import asyncio
import hashlib
import re
import threading
import time
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from app.config import AppConfig
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import load_image_from_bytes
from app.jm.clue_extractor import (
    CJK_RE,
    JAPANESE_KANA_RE,
    normalize_unicode,
    strip_doujin_brackets,
)

_OCR_LOCK = threading.Lock()
_OCR_INSTANCE: Any = None
_OCR_BOX_CACHE_LOCK = threading.Lock()
_OCR_BOX_CACHE: dict[str, list[tuple[float, float, float, float]]] = {}

UI_BOILERPLATE_RE = re.compile(
    r"(?:左右[阅閱][读讀]|上下[阅閱][读讀]|章[节節]|[评評][论論]|收[藏蔵]|喜[欢歡]|"
    r"免[费費實实][看短漫][剧劇]?|短[剧劇]|漫[剧劇]|[红紅黄黃]果|"
    r"广告|廣告|下载|下載|立即[下观觀看]|解锁|解鎖|会员|會員|\bAPP\b|"
    r"书架|書架|夜间|夜間|亮度|缓存|緩存|吐槽|弹幕|彈幕|举报|舉報|报错|報錯|"
    r"破解版|下一[话話]|上一[话話]|目[录錄]|[设設]置|分享|cover\s*illustration|"
    r"cover\s*design|禁[漫曼]天堂|^\d{1,2}:\d{2}$|^\d+\s*[-—/]\s*\d+$|^>>+$)",
    re.I,
)
SCANLATION_CREDIT_RE = re.compile(
    r"^(?:翻[译譯]|嵌字|修[图圖]|校[对對]|[图圖]源|[扫掃][图圖]|润色|潤色|"
    r"后期|後期|监制|監製|美工|整理|汉化|漢化|个人汉化|個人漢化|转译|轉譯)\s*[:：]",
    re.I,
)

FILLER_PHRASES = (
    "我是",
    "你是",
    "他是",
    "她是",
    "叫做",
    "名叫",
    "名為",
    "名为",
    "作為",
    "作为",
    "每天",
    "每日",
    "都在",
    "就是",
    "這個",
    "这个",
    "那個",
    "那个",
    "已經",
    "已经",
    "但是",
    "如果",
    "因為",
    "因为",
    "所以",
    "什麼",
    "什么",
    "怎麼",
    "怎么",
    "開始",
    "开始",
    "結束",
    "结束",
    "這樣",
    "这样",
    "一天",
    "神啊",
    "我的",
    "你的",
    "她的",
    "他的",
    "交戰中",
    "交战中",
    "度過",
    "度过",
    "可是",
    "不過",
    "不过",
    "而且",
    "雖然",
    "虽然",
    "就算",
    "難道",
    "难道",
    "真的",
    "沒有",
    "没有",
    "不要",
    "可以",
    "不行",
    "這裡",
    "这里",
    "那裡",
    "那里",
    "大家",
    "今天",
    "昨天",
    "明天",
    "剛才",
    "刚才",
    "現在",
    "现在",
    "為什麼",
    "为什么",
    "原來",
    "原来",
    "果然",
    "其實",
    "其实",
    "只是",
    "還是",
    "还是",
    "應該",
    "应该",
    "必須",
    "必须",
    "一點",
    "一点",
    "這麼",
    "这么",
    "那麼",
    "那么",
    "怎麼辦",
    "怎么办",
    "沒關係",
    "没关系",
    "對不起",
    "对不起",
    "謝謝",
    "谢谢",
    "拜託",
    "拜托",
    "個人",
    "个人",
)

PARTICLE_SPLIT_RE = re.compile(r"[！？，。…—～：:\s\[\]()【】]+|(?:的|了|嗎|吗|呢|啊|哦|吧|在|跟|與|与|和)(?=[\u4e00-\u9fff\u3040-\u30ff])")
LATIN_AUTHOR_WM_RE = re.compile(
    r"(?:@|(?:by|artist|illust|pixiv|twitter)\s*[:：]?\s*)([A-Za-z][A-Za-z0-9_.-]{2,20})\b",
    re.I,
)
LATIN_AUTHOR_BLACKLIST = frozenset(
    {
        "gmail",
        "yahoo",
        "outlook",
        "hotmail",
        "protonmail",
        "twitter",
        "pixiv",
        "fanbox",
        "fantia",
        "patreon",
        "dlsite",
        "fanza",
        "google",
        "bing",
        "baidu",
        "yandex",
        "e-hentai",
        "exhentai",
        "nhentai",
        "jmcomic",
        "18comic",
        "com",
        "net",
        "org",
        "http",
        "https",
        "www",
        "unknown",
        "anonymous",
        "original",
        "cover",
        "page",
        "pages",
        "chapter",
        "english",
        "chinese",
        "japanese",
        "translated",
        "illustration",
        "illustrator",
        "artwork",
        "manga",
        "comic",
        "doujin",
        "doujinshi",
        "sample",
        "setting",
        "settings",
        "next",
        "prev",
        "share",
        "download",
        "login",
    }
)
LATIN_TLD_RE = re.compile(r"\.(?:com|net|org|jp|cn|tw|me|io|cc|tv|moe|xyz|info|biz|co)$", re.I)


def _get_ocr_engine() -> Any:
    global _OCR_INSTANCE
    with _OCR_LOCK:
        if _OCR_INSTANCE is None:
            from rapidocr_onnxruntime import RapidOCR

            _OCR_INSTANCE = RapidOCR()
        return _OCR_INSTANCE


def _clean_entity_tokens(text: str) -> list[str]:
    work = normalize_unicode(text)
    for filler in FILLER_PHRASES:
        work = work.replace(filler, " ")
    parts = PARTICLE_SPLIT_RE.split(work)
    entities: list[str] = []
    for part in parts:
        p = part.strip(" -–—.,!?~·•「」『』")
        if len(p) < 2 or len(p) > 12 or p.isdigit():
            continue
        cjk_count = len(CJK_RE.findall(p)) + len(JAPANESE_KANA_RE.findall(p))
        if cjk_count < 2:
            continue
        if p not in entities:
            entities.append(p)
    return entities


def _has_interior_separator(line: str) -> bool:
    """Return True only when a title separator has >=2 meaningful chars on both sides."""
    for sep in ("：", ":", "|", "｜"):
        if sep not in line:
            continue
        left, _, right = line.partition(sep)
        left_chars = re.findall(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]", left)
        right_chars = re.findall(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9]", right)
        if len(left_chars) >= 2 and len(right_chars) >= 2:
            return True
    return False


def _rank_dialogue_entities(entities: list[str], cleaned_lines: list[str]) -> list[str]:
    """Prioritize entities reinforced across multiple OCR lines while keeping tie order."""
    scored: list[tuple[int, int, int, str]] = []
    for idx, ent in enumerate(entities):
        bigrams = [
            ent[i : i + 2]
            for i in range(len(ent) - 1)
            if (CJK_RE.match(ent[i]) or JAPANESE_KANA_RE.match(ent[i]))
            and (CJK_RE.match(ent[i + 1]) or JAPANESE_KANA_RE.match(ent[i + 1]))
        ]
        if bigrams:
            match_lines = sum(1 for ln in cleaned_lines if any(bg in ln for bg in bigrams))
            overlap = max(0, match_lines - 1)
        else:
            overlap = 0
        len_bonus = 1 if 3 <= len(ent) <= 8 else 0
        scored.append((-overlap, -len_bonus, idx, ent))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored]


def extract_ocr_clues_from_lines(lines: list[tuple[str, float]]) -> list[UpstreamHit]:
    """Convert raw (text, confidence) OCR lines into normalized UpstreamHit clues."""
    hits: list[UpstreamHit] = []
    seen_titles: set[str] = set()
    seen_authors: set[str] = set()
    cleaned_lines: list[str] = []
    raw_dialogue_entities: list[str] = []

    for raw_text, conf in lines:
        if conf < 0.50:
            continue
        raw_norm = normalize_unicode(raw_text)
        line = raw_norm.strip(":：-–—.,!?~·• ")
        if len(line) < 2 or UI_BOILERPLATE_RE.search(line) or SCANLATION_CREDIT_RE.search(line):
            continue
        cleaned_lines.append(line)

        for raw_handle in LATIN_AUTHOR_WM_RE.findall(raw_norm):
            handle = raw_handle.strip("._-")
            h_low = handle.casefold()
            if (
                len(handle) >= 3
                and not handle.isdigit()
                and h_low not in LATIN_AUTHOR_BLACKLIST
                and not LATIN_TLD_RE.search(handle)
                and h_low not in seen_authors
            ):
                seen_authors.add(h_low)
                seen_titles.add(h_low)
                hits.append(
                    UpstreamHit(
                        engine="ocr",
                        title=handle,
                        author=handle,
                        similarity=82.0,
                        source_site="OCR 署名/水印识别",
                        extra={"raw_text": raw_norm, "confidence": round(conf, 3)},
                    )
                )

        # Tier 1: Header / Title / Bracketed Author lines
        has_brackets = ("[" in raw_norm and "]" in raw_norm) or ("【" in raw_norm and "】" in raw_norm)
        cjk_count = len(CJK_RE.findall(line)) + len(JAPANESE_KANA_RE.findall(line))
        if conf >= 0.65 and (has_brackets or (cjk_count >= 5 and _has_interior_separator(raw_norm))):
            circle, author, clean_title = strip_doujin_brackets(line)
            if author and all(ch in "~～-_* " for ch in author):
                author = ""
            if circle and all(ch in "~～-_* " for ch in circle):
                circle = ""
            final_title = (clean_title or line).strip(":：-–—.,!?~·• ")
            if len(final_title) >= 3 and final_title.casefold() not in seen_titles:
                seen_titles.add(final_title.casefold())
                hits.append(
                    UpstreamHit(
                        engine="ocr",
                        title=final_title,
                        author=author,
                        circle=circle,
                        similarity=92.0,
                        source_site="OCR 标题/作者识别",
                        extra={"raw_text": raw_norm, "confidence": round(conf, 3)},
                    )
                )
            if has_brackets:
                continue

        # Tier 2: Extract dialogue/caption entities (names, titles, key nouns)
        for ent in _clean_entity_tokens(line):
            if ent not in raw_dialogue_entities:
                raw_dialogue_entities.append(ent)

    dialogue_entities = _rank_dialogue_entities(raw_dialogue_entities, cleaned_lines)

    # Emit combined 2-entity pair first when 2 short entities appear adjacent (e.g. "神聖騎士 狄安娜")
    if len(dialogue_entities) >= 2:
        first, second = dialogue_entities[0], dialogue_entities[1]
        if 2 <= len(first) <= 6 and 2 <= len(second) <= 5:
            pair = f"{first} {second}"
            if pair.casefold() not in seen_titles:
                seen_titles.add(pair.casefold())
                hits.append(
                    UpstreamHit(
                        engine="ocr",
                        title=pair,
                        similarity=80.0,
                        source_site="OCR 画面台词组合",
                    )
                )

    for ent in dialogue_entities[:6]:
        if ent.casefold() in seen_titles:
            continue
        seen_titles.add(ent.casefold())
        hits.append(
            UpstreamHit(
                engine="ocr",
                title=ent,
                similarity=78.0,
                source_site="OCR 画面台词提取",
            )
        )

    return hits[:10]


def _run_ocr_sync(image_bytes: bytes) -> list[tuple[str, float]]:
    img = ImageOps.exif_transpose(load_image_from_bytes(image_bytes)).convert("RGB")
    orig_w, orig_h = img.size
    engine = _get_ocr_engine()
    lines: list[tuple[str, float]] = []

    # Dedicated pass for top header bar on tall phone screenshots
    if orig_h / max(1, orig_w) >= 1.45 and orig_w >= 240 and orig_h >= 400:
        header = img.crop(
            (
                int(orig_w * 0.04),
                int(orig_h * 0.03),
                int(orig_w * 0.96),
                int(orig_h * 0.16),
            )
        )
        if header.height < 360:
            header = header.resize((header.width * 2, header.height * 2), Image.Resampling.LANCZOS)
        with _OCR_LOCK:
            header_res, _ = engine(np.array(header))
        if header_res:
            for item in header_res:
                if len(item) >= 3:
                    lines.append((str(item[1]), float(item[2])))

    work = img
    if min(work.size) < 420:
        work = work.resize((work.width * 2, work.height * 2), Image.Resampling.LANCZOS)
    elif work.width > 1800 or work.height > 2800:
        work = work.copy()
        work.thumbnail((1800, 2800), Image.Resampling.LANCZOS)

    with _OCR_LOCK:
        result, _ = engine(np.array(work))
    if result:
        for item in result:
            if len(item) >= 3:
                lines.append((str(item[1]), float(item[2])))
    norm_boxes = _extract_norm_boxes(result, work.width, work.height)
    cache_key = hashlib.sha256(image_bytes).hexdigest()
    with _OCR_BOX_CACHE_LOCK:
        if cache_key in _OCR_BOX_CACHE:
            del _OCR_BOX_CACHE[cache_key]
        _OCR_BOX_CACHE[cache_key] = norm_boxes
        while len(_OCR_BOX_CACHE) > 8:
            oldest_key = next(iter(_OCR_BOX_CACHE))
            del _OCR_BOX_CACHE[oldest_key]
    return lines


def _extract_norm_boxes(result: Any, width: int, height: int) -> list[tuple[float, float, float, float]]:
    if not result or width <= 0 or height <= 0:
        return []
    boxes: list[tuple[float, float, float, float]] = []
    for item in result:
        if not item or len(item) < 3:
            continue
        try:
            conf = float(item[2])
        except (TypeError, ValueError):
            continue
        if conf < 0.45 or not str(item[1] or "").strip():
            continue
        poly = item[0]
        if not poly or len(poly) < 4:
            continue
        try:
            xs = [float(pt[0]) for pt in poly]
            ys = [float(pt[1]) for pt in poly]
        except (TypeError, ValueError, IndexError):
            continue
        x0 = max(0.0, min(1.0, min(xs) / float(width)))
        y0 = max(0.0, min(1.0, min(ys) / float(height)))
        x1 = max(0.0, min(1.0, max(xs) / float(width)))
        y1 = max(0.0, min(1.0, max(ys) / float(height)))
        if x1 > x0 and y1 > y0:
            boxes.append((round(x0, 5), round(y0, 5), round(x1, 5), round(y1, 5)))
    return boxes


def get_cached_ocr_text_boxes(image_bytes: bytes | None) -> list[tuple[float, float, float, float]]:
    """Return cached normalized OCR text boxes for the given image bytes, if available."""
    if not image_bytes:
        return []
    cache_key = hashlib.sha256(image_bytes).hexdigest()
    with _OCR_BOX_CACHE_LOCK:
        cached = _OCR_BOX_CACHE.get(cache_key)
        return list(cached) if cached else []


def detect_text_boxes_normalized(img: Image.Image) -> list[tuple[float, float, float, float]]:
    """Run RapidOCR on a PIL image and return normalized (x0, y0, x1, y1) text boxes."""
    work = img.convert("RGB")
    if max(work.size) > 1600:
        work = work.copy()
        work.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    engine = _get_ocr_engine()
    with _OCR_LOCK:
        result, _ = engine(np.array(work))
    return _extract_norm_boxes(result, work.width, work.height)


def ocr_image_text_lines(img: Image.Image) -> list[str]:
    """Run local RapidOCR on an in-memory PIL image and return high-confidence text lines."""
    work = img.convert("RGB")
    if max(work.size) > 1600:
        work = work.copy()
        work.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
    engine = _get_ocr_engine()
    with _OCR_LOCK:
        result, _ = engine(np.array(work))
    out: list[str] = []
    if result:
        for item in result:
            if len(item) >= 3 and float(item[2]) >= 0.55:
                txt = normalize_unicode(str(item[1])).strip()
                if len(txt) >= 3 and not UI_BOILERPLATE_RE.search(txt):
                    out.append(txt)
    return out


async def search_ocr(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Extract readable manga title/dialogue clues locally using RapidOCR."""
    start = time.perf_counter()
    try:
        lines = await asyncio.wait_for(asyncio.to_thread(_run_ocr_sync, image_bytes), timeout=12.0)
        hits = extract_ocr_clues_from_lines(lines)
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="ocr",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="ocr",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"本地 OCR 识别异常: {str(exc)[:100]}",
            hint="将自动跳过文字识别，继续依赖视觉搜图引擎",
        )
