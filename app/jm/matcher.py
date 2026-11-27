"""Match extracted upstream clues against JMComic search results and score candidates."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from rapidfuzz import fuzz

from app.config import AppConfig
from app.engines.models import ExtractedClue, JmCandidate, UpstreamHit
from app.image_utils import compute_visual_signature, load_image_from_bytes, visual_similarity_detail
from app.jm.client import JmClientWrapper
from app.jm.clue_extractor import (
    CJK_RE,
    JAPANESE_KANA_RE,
    _is_noise_bracket,
    normalize_unicode,
    strip_all_brackets_for_compare,
    strip_doujin_brackets,
    to_simplified,
)

JM_ID_URL_RE = re.compile(r"(?:18comic|jmcomic)[^/]*\/(?:album|photo)\/(\d{4,8})", re.I)
CAND_SEGMENT_SPLIT_RE = re.compile(r"[\[\(【][^\[\]\(\)【】]*[\]\)】]|[|｜/／]+")


def build_jm_web_url(album_id: str, cfg: AppConfig) -> str:
    """Build browser URL for a JMComic album."""
    base = cfg.jm_web_base.rstrip("/")
    return f"{base}/album/{album_id}"


def _norm_for_match(text: str) -> str:
    cleaned = strip_all_brackets_for_compare(text)
    if not cleaned:
        return ""
    return to_simplified(cleaned).casefold()


def _candidate_title_segments(cand_title_raw: str) -> list[str]:
    """Return full normalized title plus cleaned bilingual/bracket-delimited title segments."""
    segments: list[str] = []
    full = _norm_for_match(cand_title_raw)
    if full:
        segments.append(full)

    full_has_cjk = bool(CJK_RE.search(full) or JAPANESE_KANA_RE.search(full))
    _, _, base = strip_doujin_brackets(cand_title_raw)
    work = normalize_unicode(base or cand_title_raw)
    has_explicit_dual_sep = "|" in work or "｜" in work

    for part in CAND_SEGMENT_SPLIT_RE.split(work):
        clean_part = re.sub(r"\s+", " ", part).strip(" -–—~·•")
        if not clean_part or _is_noise_bracket(clean_part):
            continue
        norm_part = to_simplified(clean_part).casefold()
        if len(norm_part) < 2 or norm_part in segments:
            continue
        # Avoid promoting short ASCII handle prefixes (e.g. "f-m-e-p") inside CJK titles into full segments
        part_has_cjk = bool(CJK_RE.search(norm_part) or JAPANESE_KANA_RE.search(norm_part))
        if full_has_cjk and not part_has_cjk and not has_explicit_dual_sep and len(norm_part) < max(10, int(len(full) * 0.45)):
            continue
        segments.append(norm_part)
    return segments


def score_candidate(
    raw: dict[str, Any],
    clues: list[ExtractedClue],
    hits: list[UpstreamHit],
    matched_queries: list[str],
    direct_id_hit: bool = False,
) -> tuple[float, list[str]]:
    """Compute transparent 0-100 relevance score and Chinese match reasons."""
    cand_title_raw = str(raw.get("title") or "").strip()
    cand_segments = _candidate_title_segments(cand_title_raw)
    _, title_parsed_author, _ = strip_doujin_brackets(cand_title_raw)

    author_pool: list[str] = []
    for candidate_author in [
        raw.get("author"),
        *(raw.get("authors") or []),
        title_parsed_author,
    ]:
        val = str(candidate_author or "").strip()
        if val and val.lower() not in {"禁漫娘", "unknown", "无"}:
            author_pool.append(to_simplified(val).casefold())
    tags_norm = [to_simplified(str(t)).casefold() for t in (raw.get("tags") or [])]

    title_clues = [c for c in clues if c.kind in ("title", "title_tw", "title_cn", "author_title")]
    author_clues = [c for c in clues if c.kind in ("author", "circle")]

    best_title_sim = 0.0
    best_weighted_title = 0.0
    best_title_source = ""
    exact_title_hit = False
    ocr_entity_hit = False
    ocr_matched_norms: set[str] = set()

    if cand_segments:
        for clue in title_clues:
            clue_norm = _norm_for_match(clue.query)
            if not clue_norm:
                continue

            clue_best_sim = 0.0
            clue_best_exact = False
            clue_ocr_matched = False

            for seg in cand_segments:
                min_len = min(len(clue_norm), len(seg))
                max_len = max(len(clue_norm), len(seg))
                len_ratio = min_len / max_len if max_len > 0 else 0.0

                r = fuzz.ratio(clue_norm, seg)
                if min_len >= 5 and (len_ratio >= 0.45 or (clue_norm in seg and len(clue_norm) >= 6)):
                    pr = fuzz.partial_ratio(clue_norm, seg) * (0.72 + 0.23 * len_ratio)
                else:
                    pr = r
                ts = fuzz.token_set_ratio(clue_norm, seg) * (0.76 + 0.18 * len_ratio)

                sim = max(r, pr, ts)
                if clue.source_engine == "ocr":
                    seg_pr = fuzz.partial_ratio(clue_norm, seg)
                    if len(clue_norm) >= 2 and clue_norm in seg:
                        entity_sim = 76.0 + min(14.0, len(clue_norm) * 3.0)
                        if entity_sim > sim:
                            sim = entity_sim
                        ocr_entity_hit = True
                        clue_ocr_matched = True
                    elif len(clue_norm) >= 5 and seg_pr >= 82.0 and len_ratio >= 0.50:
                        ocr_fuzzy_sim = 88.0 + min(10.0, len_ratio * 12.0)
                        if ocr_fuzzy_sim > sim:
                            sim = ocr_fuzzy_sim
                        ocr_entity_hit = True
                        clue_ocr_matched = True
                    elif len(clue_norm) >= 4 and seg_pr >= 75.0:
                        clue_ocr_matched = True

                seg_exact = clue_norm == seg or (len(clue_norm) >= 5 and clue_norm in seg and len_ratio >= 0.45)
                if sim > clue_best_sim:
                    clue_best_sim = sim
                if seg_exact:
                    clue_best_exact = True

            if clue_ocr_matched:
                ocr_matched_norms.add(clue_norm)

            weighted = clue_best_sim * min(1.15, max(0.75, clue.weight))
            if clue_best_exact:
                exact_title_hit = True
            if clue_best_sim > best_title_sim:
                best_title_sim = clue_best_sim
            if weighted > best_weighted_title:
                best_weighted_title = weighted
                best_title_source = clue.source_engine

    # Count pairwise-disjoint OCR tokens (shortest-first so subset+superset never double-counts)
    independent_ocr: list[str] = []
    for cand in sorted(ocr_matched_norms, key=lambda s: (len(s), s)):
        is_distinct = True
        for kept in independent_ocr:
            if cand in kept or kept in cand:
                is_distinct = False
                break
            overlap_chars = len(set(cand) & set(kept))
            if overlap_chars / min(len(cand), len(kept)) >= 0.5:
                is_distinct = False
                break
        if is_distinct:
            independent_ocr.append(cand)

    # Score author/circle agreement against author pool and tags
    author_match_score = 0.0
    for clue in author_clues:
        ac_norm = to_simplified(clue.query).casefold()
        if not ac_norm:
            continue
        for cand_a in [*author_pool, *tags_norm]:
            if ac_norm == cand_a:
                author_match_score = max(author_match_score, 22.0)
                break
            if len(ac_norm) >= 2 and (ac_norm in cand_a or cand_a in ac_norm):
                author_match_score = max(author_match_score, 15.0)
            else:
                ar = fuzz.ratio(ac_norm, cand_a)
                if ar >= 82:
                    author_match_score = max(author_match_score, 14.0)

    if author_match_score == 0.0:
        for hit in hits:
            for h_author in (hit.author, hit.circle):
                h_norm = to_simplified(h_author or "").casefold()
                if not h_norm:
                    continue
                if any(h_norm == a or (len(h_norm) >= 3 and h_norm in a) for a in [*author_pool, *tags_norm]):
                    author_match_score = 16.0
                    break
            if author_match_score > 0:
                break

    score = min(74.0, best_weighted_title * 0.72)
    score += author_match_score

    if exact_title_hit and best_title_sim >= 94.0:
        score += 12.0

    if len(independent_ocr) >= 3:
        score += 20.0
    elif len(independent_ocr) == 2:
        score += 16.0

    distinct_q_norms = {_norm_for_match(q) for q in matched_queries if _norm_for_match(q)}
    unique_q_count = len(distinct_q_norms)
    if unique_q_count >= 3:
        score += 12.0
    elif unique_q_count == 2:
        score += 7.0

    max_visual_sim = max((h.similarity or 0.0 for h in hits if h.engine != "ocr"), default=0.0)
    if best_title_source != "ocr" and best_title_sim >= 55.0:
        if max_visual_sim >= 85:
            score += 6.0
        elif max_visual_sim >= 70:
            score += 3.0

    # Prevent weak unrelated candidates from floating upward purely due to multi-query keyword overlap
    if best_title_sim < 45.0 and author_match_score == 0.0 and not direct_id_hit:
        score = min(score, 34.5)

    if direct_id_hit:
        score = max(score, 96.0)

    final_score = round(min(99.9 if not (exact_title_hit and author_match_score >= 18) else 100.0, max(5.0, score)), 1)

    reasons: list[str] = []
    if direct_id_hit:
        reasons.append("直连车牌命中")
    if len(independent_ocr) >= 2:
        reasons.append("多组画面文字交叉印证")
    if best_title_sim >= 82 or exact_title_hit:
        reasons.append("核心书名高度匹配")
    elif ocr_entity_hit:
        reasons.append("画面文字/角色命中")
    elif best_title_sim >= 58:
        reasons.append("书名部分匹配")
    if author_match_score >= 18:
        reasons.append("画师/社团完全吻合")
    elif author_match_score >= 10:
        reasons.append("画师/社团相似")
    if unique_q_count >= 2 and (best_title_sim >= 45.0 or author_match_score > 0):
        reasons.append(f"{unique_q_count} 路线索交叉命中")
    if any(q != to_simplified(q) for q in matched_queries) and best_title_sim >= 50.0:
        reasons.append("繁简变体命中")
    if not reasons:
        reasons.append("站内关键词命中")

    return final_score, reasons


async def match_clues_to_jm(
    auto_queries: list[ExtractedClue],
    all_clues: list[ExtractedClue],
    hits: list[UpstreamHit],
    jm_client: JmClientWrapper,
    cfg: AppConfig,
    favorite_ids: set[str] | None = None,
    max_candidates: int = 18,
    query_image_sig: dict[str, Any] | None = None,
) -> list[JmCandidate]:
    """Query JMComic concurrently for top clues, enrich metadata, optionally rerank covers, and prune noise."""
    fav_set = favorite_ids or set()
    sem = asyncio.Semaphore(3)

    direct_ids: set[str] = set()
    for hit in hits:
        for u in [hit.url, *hit.ext_urls]:
            m = JM_ID_URL_RE.search(u or "")
            if m:
                direct_ids.add(m.group(1))

    async def _run_query(clue: ExtractedClue) -> tuple[ExtractedClue, list[dict[str, Any]]]:
        async with sem:
            for attempt in range(2):
                try:
                    rows = await asyncio.wait_for(
                        jm_client.search(clue.query, cfg, page=1),
                        timeout=max(12, cfg.request_timeout),
                    )
                    return clue, rows
                except Exception:
                    if attempt == 0:
                        await asyncio.sleep(0.25)
            return clue, []

    query_tasks = [_run_query(q) for q in auto_queries]
    query_results = await asyncio.gather(*query_tasks) if query_tasks else []

    by_id: dict[str, dict[str, Any]] = {}
    matched_queries_map: dict[str, list[str]] = {}

    for clue, rows in query_results:
        for row in rows[:15]:
            aid = str(row.get("album_id") or "").strip()
            if not aid:
                continue
            if aid not in by_id:
                by_id[aid] = dict(row)
                matched_queries_map[aid] = []
            if clue.query not in matched_queries_map[aid]:
                matched_queries_map[aid].append(clue.query)

    for aid in direct_ids:
        if aid not in by_id:
            try:
                detail = await asyncio.wait_for(jm_client.get_album_detail(aid, cfg), timeout=max(12, cfg.request_timeout))
                if detail:
                    by_id[aid] = detail
                    matched_queries_map[aid] = [aid]
            except Exception:
                pass

    if not by_id:
        return []

    scoring_map: dict[str, ExtractedClue] = {}
    for c in [*all_clues, *auto_queries]:
        k = c.query.casefold()
        if k not in scoring_map or c.weight > scoring_map[k].weight:
            scoring_map[k] = c
    scoring_clues = list(scoring_map.values())

    preliminary: list[tuple[float, str]] = []
    for aid, raw in by_id.items():
        p_score, _ = score_candidate(
            raw,
            scoring_clues,
            hits,
            matched_queries_map.get(aid, []),
            direct_id_hit=(aid in direct_ids),
        )
        preliminary.append((p_score, aid))
    preliminary.sort(key=lambda item: item[0], reverse=True)

    enrich_ids = [
        aid for _, aid in preliminary[:8]
        if not by_id[aid].get("tags") or not by_id[aid].get("author")
    ]

    async def _enrich(aid: str) -> None:
        async with sem:
            try:
                detail = await asyncio.wait_for(jm_client.get_album_detail(aid, cfg), timeout=max(10, cfg.request_timeout))
                if detail:
                    merged = dict(by_id[aid])
                    for k in ("author", "authors", "tags", "page_count"):
                        if detail.get(k):
                            merged[k] = detail[k]
                    if detail.get("category") and not merged.get("category"):
                        merged["category"] = detail["category"]
                    by_id[aid] = merged
            except Exception:
                pass

    if enrich_ids:
        await asyncio.gather(*[_enrich(aid) for aid in enrich_ids])

    # Optional visual cover boost on top 6 candidates (bounded to 4s)
    visual_bonus_map: dict[str, tuple[float, str]] = {}
    if query_image_sig is not None and hasattr(jm_client, "get_cover_path"):
        top_cover_ids = [aid for _, aid in preliminary[:6]]

        async def _check_cover(aid: str) -> None:
            try:
                cover_path = await asyncio.wait_for(jm_client.get_cover_path(aid, cfg), timeout=3.5)
                if cover_path and cover_path.is_file():
                    cover_img = load_image_from_bytes(cover_path.read_bytes())
                    cover_sig = compute_visual_signature(cover_img)
                    vis_sim, dhash_sim, _ = visual_similarity_detail(query_image_sig, cover_sig)
                    if dhash_sim >= 78.0 and vis_sim >= 80.0:
                        visual_bonus_map[aid] = (14.0, "封面视觉高度一致")
                    elif dhash_sim >= 70.0 and vis_sim >= 74.0:
                        visual_bonus_map[aid] = (6.0, "封面视觉相似")
            except Exception:
                pass

        try:
            await asyncio.wait_for(asyncio.gather(*[_check_cover(aid) for aid in top_cover_ids]), timeout=4.2)
        except Exception:
            pass

    candidates: list[JmCandidate] = []
    for aid, raw in by_id.items():
        m_queries = matched_queries_map.get(aid, [])
        final_score, reasons = score_candidate(
            raw,
            scoring_clues,
            hits,
            m_queries,
            direct_id_hit=(aid in direct_ids),
        )
        if aid in visual_bonus_map:
            bonus, vis_reason = visual_bonus_map[aid]
            final_score = round(min(100.0, final_score + bonus), 1)
            if vis_reason not in reasons:
                reasons.insert(0, vis_reason)

        candidates.append(
            JmCandidate(
                album_id=aid,
                title=str(raw.get("title") or "").strip(),
                author=str(raw.get("author") or "").strip(),
                category=str(raw.get("category") or "").strip(),
                tags=[str(t) for t in (raw.get("tags") or [])[:10]],
                page_count=raw.get("page_count"),
                score=final_score,
                match_reasons=reasons,
                matched_queries=m_queries,
                cover_url=f"/api/jm/cover/{aid}",
                web_url=build_jm_web_url(aid, cfg),
                is_favorite=(aid in fav_set),
            )
        )

    candidates.sort(key=lambda c: (-c.score, -len(c.matched_queries), c.album_id))

    if candidates and candidates[0].score >= 62.0:
        strong = [c for c in candidates if c.score >= 38.0]
        if len(strong) >= 5:
            candidates = strong
        else:
            candidates = candidates[:max(5, len(strong))]

    return candidates[:max_candidates]


def rank_manual_jm_results(
    query: str,
    raw_items: list[dict[str, Any]],
    cfg: AppConfig,
    favorite_ids: set[str] | None = None,
) -> list[JmCandidate]:
    """Score and convert manual JM keyword search items into JmCandidate models."""
    fav_set = favorite_ids or set()
    manual_clue = ExtractedClue(query=query, kind="title", weight=1.1, source_engine="manual", label="手动搜索")
    candidates: list[JmCandidate] = []
    for raw in raw_items:
        aid = str(raw.get("album_id") or "").strip()
        if not aid:
            continue
        score, reasons = score_candidate(
            raw,
            [manual_clue],
            [],
            [query],
            direct_id_hit=(query.strip() == aid),
        )
        candidates.append(
            JmCandidate(
                album_id=aid,
                title=str(raw.get("title") or "").strip(),
                author=str(raw.get("author") or "").strip(),
                category=str(raw.get("category") or "").strip(),
                tags=[str(t) for t in (raw.get("tags") or [])[:10]],
                page_count=raw.get("page_count"),
                score=score,
                match_reasons=reasons,
                matched_queries=[query],
                cover_url=f"/api/jm/cover/{aid}",
                web_url=build_jm_web_url(aid, cfg),
                is_favorite=(aid in fav_set),
            )
        )
    candidates.sort(key=lambda c: -c.score)
    return candidates
