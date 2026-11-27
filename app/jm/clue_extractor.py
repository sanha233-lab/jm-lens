"""Doujinshi / manga title parser and JMComic search clue extractor."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Iterable
from urllib.parse import urlparse

from zhconv import convert

from app.engines.models import EngineResult, ExtractedClue, UpstreamHit

# Tags inside brackets that represent language, edition, scanlator, or event noise
NOISE_TAG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:chinese|english|japanese|korean|spanish|russian|raw|translated)$", re.I),
    re.compile(r"^(?:中国翻訳|中国語|中文|漢化|汉化|機翻|机翻|翻譯|翻译|無修正|无修正|修正|無修|无修)$", re.I),
    re.compile(r"^(?:dl版|dl|digital|decensored|uncensored|censored|mosaic|full\s*color|全彩|彩漫|単行本|單行本|单行本|デジタル)$", re.I),
    re.compile(r"^(?:c\d{2,3}|comic1(?:☆\d+)?|comitia\d*|ff\d+|sc\d+|例大祭\d*|紅楼夢\d*|サンクリ\d*)$", re.I),
    re.compile(r"(?:漢化組|汉化组|漢化|汉化|翻譯組|翻译组|個人漢化|个人汉化|嵌字|掃圖|扫图|同人誌|同人志)$", re.I),
    re.compile(r"^(?:pixiv|twitter|x|fanbox|fantia|patreon|dlsite|fanza|melonbooks|booth|toranoana)$", re.I),
    re.compile(r"^(?:ai|ai生成|ai\s*generated|ongoing|complete|wip|sample|サンプル|\d+p|\d+ページ)$", re.I),
)

YANDEX_ENGLISH_NOISE_RE = re.compile(
    r"\b(?:hentai\d*|doujinshi|doujin|manga|mangas|manhwa|manhua|webtoons?|comics?|comic|"
    r"read|online|free|raw|for\s+free|english|chinese|japanese|korean|sub|eng|"
    r"decensored|uncensored|censored|digital|dl|mosaic|final|"
    r"nhentai|hitomi|e-hentai|exhentai|imhentai|openhentai|acgmhn|jmcomic|18comic|"
    r"toonfreak|utoon|kaliscan|mangaread|anisearch|anime-planet|telegraph|"
    r"recommendations?|light\s+novel|manga\s+like|porncomics?|xxx|"
    r"pixiv|twitter|page|pages|chapter|ch\.\d+|vol\.\d+|part\s*\d+|watch|download|gallery|galleries)\b",
    re.I,
)
YANDEX_CJK_SEO_SUFFIX_RE = re.compile(
    r"(?:中国[翻翻譯][訳譯]?|中國[翻翻譯][訳譯]?|日[语語]版(?:同.*)?|中文版.*|"
    r"在[线線][阅閱]?[读讀]?.*|免[费費]漫[画畫]?.*|同人[志誌]?.*|全彩漫[画畫]?.*|"
    r"全[集彩].*|[无無]修.*|[個个]人[汉漢]化.*|[汉漢]化[版組组]?|漫蛙.*|腐宅.*|漫[画畫]分[类類].*|"
    r"最新最狂.*|最火的.*|更新[状狀][态態].*|[连連][载載]中.*)$"
)
GENERIC_BLACKLIST_PHRASES = {
    "unknown",
    "original",
    "illustration",
    "comic",
    "manga",
    "doujinshi",
    "工口漫画",
    "工口漫畫",
    "成人漫画",
    "成人漫畫",
    "同人漫画",
    "同人漫畫",
    "同人志",
    "同人誌",
    "全彩漫画",
    "全彩漫畫",
    "个人汉化",
    "個人漢化",
    "无修正",
    "無修正",
    "汉化",
    "漢化",
    "中文",
    "日语",
    "日語",
    "禁漫天堂",
}
ASCII_STOPWORD_EDGE_RE = re.compile(
    r"^(?:and|at|for|in|of|the|to|with|on|by|from|or)\b|\b(?:and|at|for|in|of|the|to|with|on|by|from|or)$",
    re.I,
)
YANDEX_KANA_AUTHOR_TITLE_RE = re.compile(r"^([ぁ-んァ-ヶー]{4,10})([\u4e00-\u9fff].{3,})$")
KANA_HYPHEN_RE = re.compile(r"(?<=[\u3040-\u30ff])-(?=[\u3040-\u30ff])")
SPACED_CJK_RE = re.compile(r"(?<=[\u3040-\u30ff\u4e00-\u9fff\u30fc])\s+(?=[\u3040-\u30ff\u4e00-\u9fff\u30fc])")

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
JAPANESE_KANA_RE = re.compile(r"[\u3040-\u30ff]")
LEADING_LEADING_BRACKET_RE = re.compile(r"^\s*(?:\([^()]*\)\s*)*\[([^\[\]]+)\]\s*")
TRAILING_BRACKET_RE = re.compile(r"\s*[\[\(【]([^\[\]\(\)【】]*)[\]\)】]\s*$")
ANY_BRACKET_RE = re.compile(r"[\[\(【]([^\[\]\(\)【】]+)[\]\)】]")


def normalize_unicode(text: str) -> str:
    """Normalize full-width ASCII/punctuation and collapse whitespace."""
    norm = unicodedata.normalize("NFKC", text or "")
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm


def _is_noise_bracket(content: str) -> bool:
    clean = normalize_unicode(content).strip()
    if not clean:
        return True
    for pat in NOISE_TAG_PATTERNS:
        if pat.search(clean):
            return True
    return False


def _has_unbalanced_brackets(text: str) -> bool:
    return (
        text.count("(") != text.count(")")
        or text.count("[") != text.count("]")
        or text.count("【") != text.count("】")
    )


def _is_broken_fragment(text: str) -> bool:
    if not text or len(text) < 2 or text.isdigit():
        return True
    if all(ch in "~～-_*·•.,!?()[]【】 " for ch in text):
        return True
    if text.endswith(("...", "…", "(", "[", "【", "-", "–", "—")):
        return True
    if _has_unbalanced_brackets(text):
        return True
    if text.lower() in GENERIC_BLACKLIST_PHRASES:
        return True
    if text.isascii() and ASCII_STOPWORD_EDGE_RE.search(text.strip()):
        return True
    return False


def strip_doujin_brackets(raw_title: str) -> tuple[str, str, str]:
    """
    Parse a doujinshi/gallery title into (circle, author, clean_title).
    Example: '(C103) [Circle (Author)] Title | 漢化標題 [XX漢化組] [DL版]'
      -> circle='Circle', author='Author', clean_title='Title | 漢化標題'
    """
    text = normalize_unicode(raw_title)
    if not text:
        return "", "", ""

    circle = ""
    author = ""

    text = re.sub(r"^\((?:c\d{2,3}|comic\d*[^)]*|comitia[^)]*|ff\d+[^)]*|例大祭[^)]*)\)\s*", "", text, flags=re.I)

    m_lead = LEADING_LEADING_BRACKET_RE.match(text)
    if m_lead:
        inside = m_lead.group(1).strip()
        if not _is_noise_bracket(inside):
            paren = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", inside)
            if paren:
                circle = paren.group(1).strip()
                author = paren.group(2).strip()
            else:
                author = inside
            text = text[m_lead.end():].strip()

    while True:
        m_tail = TRAILING_BRACKET_RE.search(text)
        if not m_tail:
            break
        inner = m_tail.group(1).strip()
        if _is_noise_bracket(inner) or len(inner) <= 2 or inner.lower() in (author.lower(), circle.lower()):
            text = text[: m_tail.start()].strip()
        elif re.match(r"^(?:rj|vj|bj)?\d+$", inner, re.I) or re.match(r"^\d+p$", inner, re.I):
            text = text[: m_tail.start()].strip()
        elif not author and 2 <= len(inner) <= 24 and not all(ch in "~～-_* " for ch in inner):
            paren = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", inner)
            if paren:
                circle = paren.group(1).strip()
                author = paren.group(2).strip()
            else:
                author = inner
            text = text[: m_tail.start()].strip()
        else:
            break

    text = re.sub(r"^(?:【[^】]*(?:漢化|汉化|翻譯|翻译|無修|无修|個人|个人|機翻|机翻|全彩)[^】]*】\s*)+", "", text)
    text = re.sub(r"^(?:\[[^\]]*(?:漢化|汉化|翻譯|翻译|無修|无修|個人|个人|機翻|机翻|全彩)[^\]]*\]\s*)+", "", text)

    return circle, author, text.strip(" -–—~")


def split_dual_titles(clean_title: str) -> list[str]:
    """Split bilingual titles separated by '|' or '｜' into distinct searchable titles."""
    if not clean_title:
        return []
    parts = re.split(r"\s*[|｜]\s*", clean_title)
    results: list[str] = []
    for part in parts:
        p = part.strip()
        p = re.sub(r"\s*[\[\(【][^\]\)】]*(?:漢化|汉化|無修|无修|dl版|digital|chinese|english)[^\]\)】]*[\]\)】]\s*$", "", p, flags=re.I).strip()
        if len(p) >= 2 and p not in results:
            results.append(p)
    return results


def strip_all_brackets_for_compare(text: str) -> str:
    """Clean a candidate JM or upstream title for fuzzy comparison."""
    _, _, base = strip_doujin_brackets(text)
    cleaned = ANY_BRACKET_RE.sub(" ", base)
    cleaned = re.sub(r"[|｜/\\]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def clean_yandex_typed_segments(raw_title: str) -> list[tuple[str, str]]:
    """
    Normalize Yandex SEO titles with spaced CJK/Japanese characters and return
    [(segment, inferred_kind)] where inferred_kind is 'author', 'circle', or 'title'.
    """
    text = normalize_unicode(raw_title)
    if not text:
        return []

    typed: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _push(val: str, kind: str) -> None:
        v = val.strip(" -–—.,!?~·•")
        if _is_broken_fragment(v):
            return
        if v.lower() in {"hentai", "doujinshi", "manga", "comic", "unknown", "original"}:
            return
        key = (v.casefold(), kind)
        if key not in seen and all(existing_v.casefold() != v.casefold() for existing_v, _ in typed):
            seen.add(key)
            typed.append((v, kind))

    circle, author, unbracketed = strip_doujin_brackets(text)
    if author:
        _push(SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", author)), "author")
    if circle:
        _push(SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", circle)), "circle")

    work = unbracketed or text
    work = YANDEX_ENGLISH_NOISE_RE.sub(" | ", work)
    chunks = re.split(r"\s*(?:\||｜|–|—|:|\s-\s|&amp;|&)\s*", work)

    for chunk in chunks:
        c = chunk.strip(" -–—.,!?~·•")
        if not c:
            continue
        c = KANA_HYPHEN_RE.sub("ー", c)
        c = SPACED_CJK_RE.sub("", c)
        c = YANDEX_CJK_SEO_SUFFIX_RE.sub("", c).strip()
        if _is_broken_fragment(c):
            continue

        sub_tokens = [tok.strip() for tok in c.split(" ") if len(tok.strip()) >= 2]
        if len(sub_tokens) >= 2 and all((CJK_RE.search(t) or JAPANESE_KANA_RE.search(t)) for t in sub_tokens):
            for tok in sub_tokens:
                tok = YANDEX_CJK_SEO_SUFFIX_RE.sub("", tok).strip()
                if len(tok) >= 2:
                    # Short pure-kana leading token is frequently the author/circle
                    kind = "author" if (len(sub_tokens) == 2 and tok == sub_tokens[0] and not CJK_RE.search(tok) and JAPANESE_KANA_RE.search(tok) and 3 <= len(tok) <= 10) else "title"
                    _push(tok, kind)
        else:
            m_kana_split = YANDEX_KANA_AUTHOR_TITLE_RE.match(c)
            if m_kana_split:
                _push(m_kana_split.group(1), "author")
                _push(m_kana_split.group(2), "title")
            else:
                _push(c, "title")

    return typed


def clean_yandex_segments(raw_title: str) -> list[str]:
    """Return cleaned Yandex title/author strings."""
    return [seg for seg, _ in clean_yandex_typed_segments(raw_title)]


def _extract_domain(hit: UpstreamHit) -> str:
    if hit.url:
        try:
            host = (urlparse(hit.url).hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            if host:
                return host
        except Exception:
            pass
    return (hit.source_site or hit.url or "unknown").lower()


def _yandex_rank_decay(rank: int) -> float:
    if rank == 0:
        return 1.35
    if rank == 1:
        return 1.25
    if rank == 2:
        return 1.15
    if rank == 3:
        return 1.00
    if rank == 4:
        return 0.90
    if 5 <= rank <= 7:
        return 0.65
    if 8 <= rank <= 11:
        return 0.38
    return 0.0


def to_simplified(text: str) -> str:
    return convert(normalize_unicode(text), "zh-cn")


def to_traditional(text: str) -> str:
    return convert(normalize_unicode(text), "zh-tw")


def _engine_base_weight(hit: UpstreamHit) -> float:
    sim = hit.similarity if hit.similarity is not None else 75.0
    if hit.engine == "ehentai":
        return 1.25
    if hit.engine == "yandex":
        return 1.0
    if hit.engine == "ocr":
        return 1.18 if sim >= 88 else 0.95
    if hit.engine == "saucenao":
        if sim >= 85:
            return 1.40
        if sim >= 70:
            return 1.15
        if sim >= 55:
            return 0.85
        return 0.0
    if hit.engine == "iqdb":
        return 0.72 if sim >= 60 else 0.0
    if hit.engine == "ascii2d":
        return 0.90
    return 0.65


def extract_clues_from_hits(hits: Iterable[UpstreamHit]) -> tuple[list[ExtractedClue], list[ExtractedClue]]:
    """
    Distill high-signal search clues from upstream engine hits.
    Returns (auto_queries, all_clues).
    """
    hits_list = list(hits)
    clue_map: dict[str, ExtractedClue] = {}

    # Track Yandex segment consensus across distinct domains weighted by rank decay
    yandex_domain_best: dict[str, dict[str, float]] = defaultdict(dict)
    yandex_parsed_hits: list[tuple[int, str, float, list[tuple[str, str]]]] = []

    y_rank = 0
    for hit in hits_list:
        if hit.engine != "yandex":
            continue
        decay = _yandex_rank_decay(y_rank)
        domain = _extract_domain(hit)
        if decay <= 0.0:
            y_rank += 1
            continue

        typed_segs = clean_yandex_typed_segments(hit.title)
        # Also mine clean bracketed/CJK clues from Yandex description snippet
        desc = str((hit.extra or {}).get("content") or "").strip()
        if desc and len(desc) <= 220:
            c_desc, a_desc, clean_desc = strip_doujin_brackets(desc)
            if a_desc:
                typed_segs.append((SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", a_desc)), "author"))
            if c_desc:
                typed_segs.append((SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", c_desc)), "circle"))
            if clean_desc != desc:
                for seg, k in clean_yandex_typed_segments(clean_desc):
                    if len(seg) >= 3:
                        typed_segs.append((seg, k))

        # Deduplicate per hit before accumulating across domains
        dedup_hit_segs: list[tuple[str, str]] = []
        seen_in_hit: set[str] = set()
        for seg, kind in typed_segs:
            cf = seg.casefold()
            if cf in seen_in_hit:
                continue
            seen_in_hit.add(cf)
            dedup_hit_segs.append((seg, kind))
            prev = yandex_domain_best[cf].get(domain, 0.0)
            if decay > prev:
                yandex_domain_best[cf][domain] = decay

        yandex_parsed_hits.append((y_rank, domain, decay, dedup_hit_segs))
        y_rank += 1

    def _add_clue(query: str, kind: str, weight: float, source_engine: str, label: str) -> None:
        q = normalize_unicode(query)
        if _is_broken_fragment(q):
            return
        if q.lower() in GENERIC_BLACKLIST_PHRASES:
            return
        key = q.casefold()
        existing = clue_map.get(key)
        if existing is None or weight > existing.weight:
            clue_map[key] = ExtractedClue(
                query=q,
                kind=kind,  # type: ignore[arg-type]
                weight=round(weight, 3),
                source_engine=source_engine,
                label=label,
            )

    # Process Yandex hits with distinct-domain consensus + rank decay
    for y_rank, _, decay, segs in yandex_parsed_hits:
        for idx, (seg, kind) in enumerate(segs):
            cf = seg.casefold()
            dom_scores = yandex_domain_best.get(cf, {})
            dom_count = len(dom_scores)

            # Drop unrepeated long English fragments (likely SEO noise)
            if not (CJK_RE.search(seg) or JAPANESE_KANA_RE.search(seg)) and len(seg) > 28 and dom_count < 2:
                continue

            if dom_count >= 3:
                consensus_mult = 1.45
            elif dom_count == 2:
                consensus_mult = 1.28
            elif y_rank <= 1:
                consensus_mult = 0.84
            elif y_rank <= 4:
                consensus_mult = 0.70
            else:
                consensus_mult = 0.55

            seg_w = decay * consensus_mult * (1.0 if idx == 0 else 0.96)
            if CJK_RE.search(seg) or JAPANESE_KANA_RE.search(seg):
                seg_w *= 1.1

            label = "Yandex 画师线索" if kind == "author" else ("Yandex 社团线索" if kind == "circle" else ("Yandex 共识线索" if dom_count >= 2 else "Yandex 标题"))
            if kind == "title" and len(seg) < 3:
                continue
            _add_clue(seg, kind, seg_w, "yandex", label)

            if kind == "title" and CJK_RE.search(seg):
                tw = to_traditional(seg)
                cn = to_simplified(seg)
                if tw != seg:
                    _add_clue(tw, "title_tw", seg_w * 0.97, "yandex", "繁体变体")
                if cn != seg and cn != tw:
                    _add_clue(cn, "title_cn", seg_w * 0.93, "yandex", "简体变体")

    # Process OCR hits with explicit title/entity priority
    for hit in hits_list:
        if hit.engine != "ocr":
            continue
        base_w = _engine_base_weight(hit)
        raw_t = (hit.title or "").strip()
        if raw_t and not _is_broken_fragment(raw_t):
            label = "OCR 标题识别" if (hit.similarity or 0) >= 88 else "OCR 画面台词"
            _add_clue(raw_t, "title", base_w, "ocr", label)
            if CJK_RE.search(raw_t) and " " not in raw_t:
                tw = to_traditional(raw_t)
                cn = to_simplified(raw_t)
                if tw != raw_t:
                    _add_clue(tw, "title_tw", base_w * 0.98, "ocr", "OCR 繁体")
                if cn != raw_t and cn != tw:
                    _add_clue(cn, "title_cn", base_w * 0.94, "ocr", "OCR 简体")
        if hit.author and not _is_broken_fragment(hit.author):
            _add_clue(hit.author, "author", base_w * 0.95, "ocr", "OCR 画师")
        if hit.circle and hit.circle != hit.author and not _is_broken_fragment(hit.circle):
            _add_clue(hit.circle, "circle", base_w * 0.85, "ocr", "OCR 社团")

    # Process SauceNAO / E-Hentai / ASCII2D / IQDB hits
    for hit in hits_list:
        if hit.engine in ("yandex", "ocr"):
            continue
        base_w = _engine_base_weight(hit)
        if base_w <= 0.0:
            continue

        raw_candidates: list[str] = []
        if hit.title_jp:
            raw_candidates.append(hit.title_jp)
        if hit.title and hit.title != hit.title_jp:
            raw_candidates.append(hit.title)
        eng_name = str(hit.extra.get("eng_name") or "").strip() if hit.extra else ""
        if eng_name and eng_name not in raw_candidates:
            raw_candidates.append(eng_name)

        parsed_author = hit.author.strip()
        parsed_circle = hit.circle.strip()

        clean_titles: list[str] = []
        for raw_title in raw_candidates:
            if hit.engine == "iqdb" and "匹配" in raw_title:
                continue
            circle, author, clean = strip_doujin_brackets(raw_title)
            if not parsed_circle and circle:
                parsed_circle = circle
            if not parsed_author and author:
                parsed_author = author

            for part in split_dual_titles(clean):
                if part not in clean_titles:
                    clean_titles.append(part)

        for idx, t in enumerate(clean_titles):
            title_w = base_w * (1.0 if idx == 0 else 0.92)
            if CJK_RE.search(t):
                title_w *= 1.08
            _add_clue(t, "title", title_w, hit.engine, "核心书名")

            if CJK_RE.search(t):
                tw = to_traditional(t)
                cn = to_simplified(t)
                if tw != t:
                    _add_clue(tw, "title_tw", title_w * 0.98, hit.engine, "繁体变体")
                if cn != t and cn != tw:
                    _add_clue(cn, "title_cn", title_w * 0.94, hit.engine, "简体变体")

            sub_split = re.split(r"\s*[-:~—～]\s*", t)
            if len(sub_split) > 1 and len(sub_split[0].strip()) >= 4 and len(t) > 16:
                _add_clue(sub_split[0].strip(), "title", title_w * 0.84, hit.engine, "主标题片段")

        if parsed_author:
            _add_clue(parsed_author, "author", base_w * 0.82, hit.engine, "画师")
            if clean_titles:
                short_t = clean_titles[0]
                if len(short_t) <= 24:
                    _add_clue(f"{parsed_author} {short_t}", "author_title", base_w * 0.92, hit.engine, "画师+书名")

        if parsed_circle and parsed_circle.lower() != parsed_author.lower():
            _add_clue(parsed_circle, "circle", base_w * 0.72, hit.engine, "社团")

        if hit.material and hit.material.lower() not in {"original", "オリジナル"}:
            _add_clue(hit.material, "title", base_w * 0.55, hit.engine, "原作")

    sorted_clues = sorted(clue_map.values(), key=lambda c: (-c.weight, len(c.query)))

    high_signal = [c for c in sorted_clues if c.weight >= 0.78]
    pool = high_signal if high_signal else sorted_clues[:2]

    auto_queries: list[ExtractedClue] = []
    seen_q: set[str] = set()
    seen_norm: set[str] = set()

    def _norm_q(q: str) -> str:
        return to_simplified(q).casefold()

    # Reserve 2-3 high-signal OCR clues so OCR text rescues unindexed new manga
    ocr_pool = [c for c in pool if c.source_engine == "ocr"]
    visual_pool = [c for c in pool if c.source_engine != "ocr"]

    # Up to 4 visual clues (3 titles + 1 author/circle if present), deduplicating SC/TC variants
    for clue in visual_pool:
        if len(auto_queries) >= 3:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if clue.kind in ("title", "title_tw", "title_cn", "author_title") and qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)

    for clue in visual_pool:
        if len(auto_queries) >= 4:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if clue.kind in ("author", "circle") and qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)

    max_vis_weight = max((c.weight for c in visual_pool), default=0.0)
    ocr_slot_cap = 3 if (not visual_pool or max_vis_weight < 1.25 or len(auto_queries) <= 2) else 2

    ocr_added = 0
    for clue in ocr_pool:
        if len(auto_queries) >= 6 or ocr_added >= ocr_slot_cap:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)
            ocr_added += 1

    for clue in pool:
        if len(auto_queries) >= 6:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)

    for clue in pool:
        if len(auto_queries) >= 4:
            break
        qk = clue.query.casefold()
        if qk not in seen_q and clue.weight >= 1.15:
            auto_queries.append(clue)
            seen_q.add(qk)

    visible_clues = list(sorted_clues[:14])
    visible_keys = {c.query.casefold() for c in visible_clues}
    for aq in auto_queries:
        if aq.query.casefold() not in visible_keys:
            visible_clues.append(aq)
            visible_keys.add(aq.query.casefold())

    return auto_queries, visible_clues


def extract_clues_from_engine_results(results: list[EngineResult]) -> tuple[list[ExtractedClue], list[ExtractedClue]]:
    """Collect hits across all engine results and extract clues."""
    all_hits: list[UpstreamHit] = []
    for res in results:
        if res.status == "ok":
            all_hits.extend(res.hits)
    return extract_clues_from_hits(all_hits)
