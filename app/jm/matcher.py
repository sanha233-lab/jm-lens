"""Match extracted upstream clues against JMComic search results and score candidates."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from typing import Any

from rapidfuzz import fuzz

from app.config import AppConfig
from app.engines.models import AltVersion, ExtractedClue, JmCandidate, UpstreamHit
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
CAND_SEGMENT_SPLIT_RE = re.compile(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|[|｜/／+＋]+")

PLACEHOLDER_AUTHORS: frozenset[str] = frozenset(
    {
        "禁漫娘",
        "unknown",
        "无",
        "不确定",
        "未知",
        "佚名",
        "匿名",
        "none",
        "n/a",
        "na",
        "various",
        "anonymous",
        "various artists",
        "不详",
        "不明",
        "暂无",
        "待定",
        "其他",
        "其它",
        "杂项",
        "未分类",
        "anthology",
        "合集",
        "多画师",
    }
)


def _is_placeholder_author(val: str) -> bool:
    """Return True if an author field is empty or a generic placeholder (e.g. 不確定 / Unknown)."""
    norm = to_simplified(str(val or "").strip()).casefold()
    return not norm or norm in PLACEHOLDER_AUTHORS


def build_jm_web_url(album_id: str, cfg: AppConfig) -> str:
    """Build browser URL for a JMComic album."""
    base = cfg.jm_web_base.rstrip("/")
    return f"{base}/album/{album_id}"


def _norm_for_match(text: str) -> str:
    cleaned = strip_all_brackets_for_compare(text)
    if not cleaned:
        return ""
    # Runs of placeholder circles stand in for unread characters in OCR'd or
    # partially obscured titles. Left in place they drag down every similarity ratio
    # against an intact catalogue title.
    cleaned = re.sub(r"[◯○●◎]{2,}", "", cleaned)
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


def _format_jm_and_query(query: str) -> str:
    """Convert 2-3 token CJK/mixed queries into JMComic '+tok1 +tok2' AND syntax."""
    norm = normalize_unicode(query).strip()
    if not norm or "+" in norm:
        return norm
    toks = [t for t in norm.split(" ") if t]
    if not (2 <= len(toks) <= 3):
        return norm
    if any(len(t) < 2 for t in toks):
        return norm
    if not any(CJK_RE.search(t) or JAPANESE_KANA_RE.search(t) for t in toks):
        return norm
    return " ".join(f"+{t}" for t in toks)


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
        if val and not _is_placeholder_author(val):
            author_pool.append(to_simplified(val).casefold())
    tags_norm = [to_simplified(str(t)).casefold() for t in (raw.get("tags") or [])]

    title_clues = [c for c in clues if c.kind in ("title", "title_tw", "title_cn", "author_title")]
    author_clues = [c for c in clues if c.kind in ("author", "circle")]

    best_title_sim = 0.0
    best_weighted_title = 0.0
    best_title_source = ""
    best_title_engines = 0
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
                if min_len >= 5 and (len_ratio >= 0.40 or (len(clue_norm) >= 8 and len_ratio >= 0.25)):
                    ts = fuzz.token_set_ratio(clue_norm, seg) * (0.76 + 0.18 * len_ratio)
                else:
                    ts = r

                sim = max(r, pr, ts)
                if clue.source_engine == "ocr":
                    seg_pr = fuzz.partial_ratio(clue_norm, seg)
                    if len(clue_norm) >= 3 and clue_norm in seg:
                        entity_sim = 74.0 + min(16.0, len(clue_norm) * 2.5)
                        if entity_sim > sim:
                            sim = entity_sim
                        ocr_entity_hit = True
                        clue_ocr_matched = True
                    elif len(clue_norm) == 2 and clue_norm in seg:
                        sim = min(sim, 48.0)
                        clue_ocr_matched = True
                    elif len(clue_norm) >= 5 and seg_pr >= 82.0 and len_ratio >= 0.50:
                        ocr_fuzzy_sim = 88.0 + min(10.0, len_ratio * 12.0)
                        if ocr_fuzzy_sim > sim:
                            sim = ocr_fuzzy_sim
                        ocr_entity_hit = True
                        clue_ocr_matched = True
                    elif len(clue_norm) >= 4 and seg_pr >= 75.0:
                        clue_ocr_matched = True

                # A clue that is a long shared prefix of the candidate title is almost
                # always the same work: catalogues append subtitle / edition / episode
                # after the bare name, which makes ratio() and the short-clue guard
                # above underrate an otherwise exact head match.
                common_prefix = 0
                for _a, _b in zip(clue_norm, seg):
                    if _a != _b:
                        break
                    common_prefix += 1
                prefix_head = clue_norm[:common_prefix]
                if (
                    common_prefix >= 4
                    and common_prefix / max(1, len(clue_norm)) >= 0.30
                    and (CJK_RE.search(prefix_head) or JAPANESE_KANA_RE.search(prefix_head))
                ):
                    sim = max(sim, 82.0)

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
                best_title_engines = max(len(clue.source_engines or []), 1 if clue.source_engine else 0)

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

    # e-hentai reports the author of whatever gallery it matched, and a catalogue
    # sweep produces several distinct titles at once. Relying on the "跨站" marker
    # alone was unstable: the same hits arrive tagged or untagged depending on whether
    # the external metadata bridge answered, which flipped gonza between 92 and 100
    # across runs. Count the cluster instead - it comes from the engine itself.
    eh_title_count = len({
        _norm_for_match(h.title) for h in hits if h.engine == "ehentai" and h.title
    })
    eh_catalogue_sweep = eh_title_count >= 3

    # Score author/circle agreement against author pool and tags
    author_match_score = 0.0
    for clue in author_clues:
        if eh_catalogue_sweep:
            clue_engs = {e for e in (clue.source_engines or ([clue.source_engine] if clue.source_engine else [])) if e}
            if clue_engs == {"ehentai"}:
                continue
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
            if eh_catalogue_sweep and hit.engine == "ehentai":
                continue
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

    # Anti-inflation: deduplicate matched queries by normalized text, then merge
    # multiple queries/dimensions from the same engine into a single vote so one
    # noisy engine cannot self-corroborate by emitting several related titles or
    # its own title+author pair.
    clue_engine_lookup: dict[str, tuple[str, float]] = {}
    for clue in clues:
        qn = _norm_for_match(clue.query)
        if not qn:
            continue
        eng = clue.source_engine or "unknown"
        prev = clue_engine_lookup.get(qn)
        if prev is None or clue.weight > prev[1]:
            clue_engine_lookup[qn] = (eng, clue.weight)

    matched_engines: set[str] = set()
    seen_norm_q: set[str] = set()
    for raw_q in matched_queries:
        qn = _norm_for_match(raw_q)
        if not qn or _is_placeholder_author(qn) or qn in seen_norm_q:
            continue
        seen_norm_q.add(qn)
        eng = clue_engine_lookup.get(qn, ("unknown", 0.0))[0]
        matched_engines.add(eng)

    unique_q_count = len(matched_engines)

    if unique_q_count >= 3:
        score += 12.0
    elif unique_q_count == 2:
        score += 7.0

    # Character / material / tag overlap bonus (max +10.0)
    char_terms: list[str] = []
    material_terms: list[str] = []
    for hit in hits:
        for part in re.split(r"[,，、/／]+", hit.characters or ""):
            c_norm = _norm_for_match(part)
            if c_norm and not _is_placeholder_author(c_norm) and c_norm not in char_terms:
                char_terms.append(c_norm)
        for m_raw in (hit.material, (hit.extra or {}).get("series_cn") if hit.extra else ""):
            m_norm = _norm_for_match(str(m_raw or ""))
            if (
                m_norm
                and len(m_norm) >= 2
                and m_norm not in {"original", "オリジナル", "unknown"}
                and m_norm not in material_terms
            ):
                material_terms.append(m_norm)

    category_norm = _norm_for_match(str(raw.get("category") or ""))
    cand_tag_fields = [*tags_norm, *cand_segments]
    cand_all_fields = [*cand_tag_fields, category_norm] if category_norm else cand_tag_fields

    char_hit = False
    for ct in char_terms:
        if len(ct) == 1:
            if any(ct == f for f in cand_tag_fields):
                char_hit = True
                break
        elif any(ct == f or ct in f for f in cand_tag_fields):
            char_hit = True
            break

    material_hit = False
    for mt in material_terms:
        if any(mt == f or mt in f or (len(f) >= 2 and f in mt) for f in cand_all_fields):
            material_hit = True
            break

    char_mat_bonus = min(10.0, (7.0 if char_hit else 0.0) + (4.5 if material_hit else 0.0))
    score += char_mat_bonus

    consensus_title_bonus = 0.0
    if best_title_sim >= 70.0 and best_title_engines >= 2:
        consensus_title_bonus = 7.0 if best_title_engines >= 3 else 4.5
        score += consensus_title_bonus

    max_visual_sim = max((h.similarity or 0.0 for h in hits if h.engine not in ("ocr", "vlm")), default=0.0)
    if best_title_source != "ocr" and (best_title_source != "vlm" or best_title_engines >= 2) and best_title_sim >= 55.0:
        if max_visual_sim >= 85:
            score += 6.0
        elif max_visual_sim >= 70:
            score += 3.0

    # Prevent weak unrelated candidates from floating upward purely due to multi-query keyword overlap
    if best_title_sim < 45.0 and author_match_score == 0.0 and char_mat_bonus < 6.0 and not direct_id_hit:
        score = min(score, 34.5)

    if direct_id_hit:
        score = max(score, 96.0)

    final_score = round(min(99.9 if not (exact_title_hit and author_match_score >= 18) else 100.0, max(5.0, score)), 1)

    reasons: list[str] = []
    if direct_id_hit:
        reasons.append("直连车牌命中")
    if len(independent_ocr) >= 2:
        reasons.append("多组画面文字交叉印证")
    if consensus_title_bonus > 0:
        reasons.append("多引擎交叉印证")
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
    if char_mat_bonus > 0:
        reasons.append("角色/原作标签吻合")
    if unique_q_count >= 2 and (best_title_sim >= 45.0 or author_match_score > 0):
        reasons.append(f"{unique_q_count} 路线索交叉命中")
    if any(q != to_simplified(q) for q in matched_queries) and best_title_sim >= 50.0:
        reasons.append("繁简变体命中")
    if not reasons:
        reasons.append("站内关键词命中")

    return final_score, reasons


_DEBUG_INGEST = bool(os.environ.get("JM_DEBUG_INGEST"))


async def match_clues_to_jm(
    auto_queries: list[ExtractedClue],
    all_clues: list[ExtractedClue],
    hits: list[UpstreamHit],
    jm_client: JmClientWrapper,
    cfg: AppConfig,
    favorite_ids: set[str] | None = None,
    max_candidates: int = 30,
    query_image_sig: dict[str, Any] | None = None,
    expand_authors: bool = True,
    fallback_tag_queries: list[str] | None = None,
    search_cache: dict[str, list[dict[str, Any]]] | None = None,
    detail_cache: dict[str, dict[str, Any] | None] | None = None,
    query_img: Any = None,
) -> list[JmCandidate]:
    """Query JMComic concurrently for clues, expand author catalogs, optionally rerank covers, and recall fallback tags."""
    fav_set = favorite_ids or set()
    sem = asyncio.Semaphore(3)

    direct_ids: set[str] = set()
    for hit in hits:
        for u in [hit.url, *hit.ext_urls]:
            m = JM_ID_URL_RE.search(u or "")
            if m:
                direct_ids.add(m.group(1))

    async def _search_raw(raw_q: str) -> list[dict[str, Any]]:
        cache_key = normalize_unicode(raw_q).casefold()
        if search_cache is not None and cache_key in search_cache:
            return list(search_cache[cache_key])
        async with sem:
            if search_cache is not None and cache_key in search_cache:
                return list(search_cache[cache_key])
            for attempt in range(2):
                try:
                    rows = await asyncio.wait_for(
                        jm_client.search(raw_q, cfg, page=1),
                        timeout=max(12, cfg.request_timeout),
                    )
                    if search_cache is not None:
                        search_cache[cache_key] = list(rows)
                    return rows
                except Exception:
                    if attempt == 0:
                        await asyncio.sleep(0.25)
            return []

    async def _run_query_text(query_text: str) -> list[dict[str, Any]]:
        norm_q = normalize_unicode(query_text).strip()
        and_q = _format_jm_and_query(norm_q)
        if and_q != norm_q:
            rows = await _search_raw(and_q)
            if rows:
                return rows
            toks = [t for t in norm_q.split(" ") if t]
            cjk_toks = [t for t in toks if len(t) >= 2 and (CJK_RE.search(t) or JAPANESE_KANA_RE.search(t))]
            if cjk_toks and len(cjk_toks) < len(toks):
                cjk_fb = " ".join(f"+{t}" for t in cjk_toks) if len(cjk_toks) >= 2 else cjk_toks[0]
                cjk_rows = await _search_raw(cjk_fb)
                if cjk_rows:
                    return cjk_rows
            if len(toks) == 2 and len(toks[1]) >= 2 and (CJK_RE.search(toks[1]) or JAPANESE_KANA_RE.search(toks[1])):
                tail_rows = await _search_raw(toks[1])
                if tail_rows:
                    return tail_rows
        return await _search_raw(norm_q)

    async def _run_query(clue: ExtractedClue) -> tuple[ExtractedClue, list[dict[str, Any]]]:
        rows = await _run_query_text(clue.query)
        return clue, rows

    query_tasks = [_run_query(q) for q in auto_queries]
    query_results = await asyncio.gather(*query_tasks) if query_tasks else []

    by_id: dict[str, dict[str, Any]] = {}
    matched_queries_map: dict[str, list[str]] = {}
    fallback_ids: set[str] = set()

    def _ingest_rows(query_label: str, rows: list[dict[str, Any]], limit: int = 15, is_fallback_row: bool = False) -> None:
        if _DEBUG_INGEST:
            top_ids = [str(r.get("album_id")) for r in rows[:6]]
            print(
                f"[ingest] q={query_label[:38]!r} rows={len(rows)} limit={limit} top={top_ids}",
                file=sys.stderr,
            )
        for row in rows[:limit]:
            aid = str(row.get("album_id") or "").strip()
            if not aid:
                continue
            if aid not in by_id:
                by_id[aid] = dict(row)
                matched_queries_map[aid] = []
                if is_fallback_row:
                    fallback_ids.add(aid)
            if query_label not in matched_queries_map[aid]:
                matched_queries_map[aid].append(query_label)

    for clue, rows in query_results:
        row_limit = 40 if (clue.kind in ("author", "circle") or len(rows) <= 45) else 20
        _ingest_rows(clue.query, rows, limit=row_limit, is_fallback_row=False)

    for aid in direct_ids:
        if aid not in by_id:
            try:
                if detail_cache is not None and aid in detail_cache:
                    detail = detail_cache[aid]
                else:
                    detail = await asyncio.wait_for(jm_client.get_album_detail(aid, cfg), timeout=max(12, cfg.request_timeout))
                    if detail_cache is not None:
                        detail_cache[aid] = detail
                if detail:
                    by_id[aid] = detail
                    matched_queries_map[aid] = [aid]
            except Exception:
                pass

    scoring_map: dict[str, ExtractedClue] = {}
    for c in [*all_clues, *auto_queries]:
        k = c.query.casefold()
        if k not in scoring_map or c.weight > scoring_map[k].weight:
            scoring_map[k] = c
    scoring_clues = list(scoring_map.values())

    # Query Relaxation: if long title queries yielded <2 albums, retry with longest CJK/kana core segment
    if len(by_id) < 2 and scoring_clues:
        searched_cf = {normalize_unicode(q.query).casefold() for q in auto_queries}
        relax_queries: list[str] = []
        relax_seen: set[str] = set()
        for c in sorted(scoring_clues, key=lambda item: -item.weight):
            if c.kind not in ("title", "title_tw", "title_cn"):
                continue
            raw_q = normalize_unicode(c.query).strip()
            if len(raw_q) < 9:
                continue
            _, _, stripped_q = strip_doujin_brackets(raw_q)
            stripped_q = re.sub(r"^(?:[A-Za-z0-9_.:・\-&]{2,24}|[\u3040-\u30ff\u4e00-\u9fff]{2,12})\s*\([^()]{2,24}\)\s+", "", stripped_q or raw_q)
            stripped_q = re.sub(r"(?:\s*\([^()]{1,40}\))+\s*$", "", stripped_q).strip(" -–—~")
            parts = [
                p.strip(" -–—~·•:：()[]【】")
                for p in re.split(r"[\s:：\-–—~～]+", stripped_q)
                if p.strip()
            ]
            valid_parts = [p for p in parts if 4 <= len(p) < len(raw_q)]
            valid_parts.sort(key=lambda p: (0 if (CJK_RE.search(p) or JAPANESE_KANA_RE.search(p)) else 1, -len(p)))
            candidate_short = valid_parts[0] if valid_parts else ""
            if not candidate_short:
                cjk_only = "".join(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff]+", stripped_q))
                if len(cjk_only) >= 6:
                    candidate_short = cjk_only[:7]
            if candidate_short:
                cf = candidate_short.casefold()
                if cf not in searched_cf and cf not in relax_seen:
                    relax_seen.add(cf)
                    relax_queries.append(candidate_short)
            if len(relax_queries) >= 2:
                break
        if relax_queries:
            rx_results = await asyncio.gather(*[_run_query_text(rq) for rq in relax_queries])
            for rq, rows in zip(relax_queries, rx_results):
                _ingest_rows(rq, rows, limit=15, is_fallback_row=False)

    def _score_preliminary() -> list[tuple[float, str]]:
        scored: list[tuple[float, str]] = []
        for aid, raw in by_id.items():
            p_score, _ = score_candidate(
                raw,
                scoring_clues,
                hits,
                matched_queries_map.get(aid, []),
                direct_id_hit=(aid in direct_ids),
            )
            scored.append((p_score, aid))
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored

    preliminary = _score_preliminary()

    # Author Catalog Expansion: discover sibling tankobon / chapters by confirmed authors
    if expand_authors and by_id:
        searched_norm = {to_simplified(q.query).casefold() for q in auto_queries}
        upstream_author_cands: list[str] = []
        seed_author_cands: list[str] = []
        seen_exp_norm: set[str] = set()

        for clue in sorted(scoring_clues, key=lambda c: -c.weight):
            if clue.kind in ("author", "circle") and clue.weight >= 0.85 and not _is_placeholder_author(clue.query):
                nk = to_simplified(clue.query).casefold()
                if nk not in searched_norm and nk not in seen_exp_norm:
                    seen_exp_norm.add(nk)
                    upstream_author_cands.append(clue.query)

        for p_score, aid in preliminary[:2]:
            if p_score < 76.0:
                continue
            raw_cand = by_id[aid]
            _, bracket_author, _ = strip_doujin_brackets(str(raw_cand.get("title") or ""))
            cand_author = str(raw_cand.get("author") or "").strip() or bracket_author
            if cand_author and not _is_placeholder_author(cand_author) and len(cand_author) >= 2:
                nk = to_simplified(cand_author).casefold()
                if nk not in searched_norm and nk not in seen_exp_norm:
                    seen_exp_norm.add(nk)
                    seed_author_cands.append(cand_author)

        expand_list = [*upstream_author_cands, *seed_author_cands][:2]
        seed_only_norm = {to_simplified(a).casefold() for a in seed_author_cands} - {
            to_simplified(a).casefold() for a in upstream_author_cands
        }
        if expand_list:
            exp_results = await asyncio.gather(*[_run_query_text(a) for a in expand_list])
            added_any = False
            for a_name, rows in zip(expand_list, exp_results):
                if not rows:
                    continue
                is_seed_only = to_simplified(a_name).casefold() in seed_only_norm
                exp_limit = 35 if len(rows) <= 50 else 20
                if is_seed_only:
                    # Only ingest genuinely new sibling albums without self-inflating the seed album
                    new_rows = [r for r in rows if str(r.get("album_id") or "").strip() not in by_id]
                    if new_rows:
                        _ingest_rows(a_name, new_rows, limit=exp_limit, is_fallback_row=False)
                        added_any = True
                else:
                    _ingest_rows(a_name, rows, limit=exp_limit, is_fallback_row=False)
                    if a_name.casefold() not in scoring_map:
                        scoring_map[a_name.casefold()] = ExtractedClue(
                            query=a_name,
                            kind="author",
                            weight=0.95,
                            source_engine="jm_expand",
                            label="画师目录扩散",
                        )
                    added_any = True
            if added_any:
                scoring_clues = list(scoring_map.values())
                preliminary = _score_preliminary()

    # Fallback Tag Recall when exact title/author clues returned nothing strong
    top_pre_score = preliminary[0][0] if preliminary else 0.0
    if (not by_id or top_pre_score < 68.0) and fallback_tag_queries:
        clean_fb: list[str] = []
        for tq in fallback_tag_queries:
            s = str(tq or "").strip()
            if len(s) >= 2 and s not in clean_fb:
                clean_fb.append(s)
            if len(clean_fb) >= 2:
                break
        if clean_fb:
            fb_results = await asyncio.gather(*[_run_query_text(q) for q in clean_fb])
            for fq, rows in zip(clean_fb, fb_results):
                _ingest_rows(fq, rows, limit=10, is_fallback_row=True)
            if by_id:
                preliminary = _score_preliminary()

    if not by_id:
        return []

    enrich_ids = [
        aid for _, aid in preliminary[:8]
        if not by_id[aid].get("tags") or not by_id[aid].get("author")
    ]

    async def _enrich(aid: str) -> None:
        if detail_cache is not None and aid in detail_cache:
            detail = detail_cache[aid]
        else:
            async with sem:
                try:
                    detail = await asyncio.wait_for(jm_client.get_album_detail(aid, cfg), timeout=max(10, cfg.request_timeout))
                    if detail_cache is not None:
                        detail_cache[aid] = detail
                except Exception:
                    detail = None
        if detail:
            merged = dict(by_id[aid])
            for k in ("author", "authors", "tags", "page_count"):
                if detail.get(k):
                    merged[k] = detail[k]
            if detail.get("category") and not merged.get("category"):
                merged["category"] = detail["category"]
            by_id[aid] = merged

    if enrich_ids:
        await asyncio.gather(*[_enrich(aid) for aid in enrich_ids])

    # Optional visual cover boost on top 6 candidates (bounded to 4s), with SIFT fallback for cropped/watermarked covers
    visual_bonus_map: dict[str, tuple[float, str]] = {}
    if (query_image_sig is not None or query_img is not None) and hasattr(jm_client, "get_cover_path"):
        top_cover_ids = [aid for _, aid in preliminary[:6]]
        cover_sift_qfeat: Any = None
        cover_sift_checked = False
        cover_sift_lock = asyncio.Lock()

        async def _get_cover_qfeat() -> Any:
            nonlocal cover_sift_qfeat, cover_sift_checked
            if cover_sift_checked:
                return cover_sift_qfeat
            async with cover_sift_lock:
                if cover_sift_checked:
                    return cover_sift_qfeat
                cover_sift_checked = True
                if query_img is not None:
                    qw, qh = getattr(query_img, "size", (0, 0))
                    if qh > 0 and 0.5 <= (qw / float(qh)) <= 1.15:
                        from app.jm.page_verifier import prepare_query_features

                        qfeat_tmp = await asyncio.to_thread(prepare_query_features, query_img)
                        if qfeat_tmp.descriptors is not None and len(qfeat_tmp.descriptors) >= 12:
                            cover_sift_qfeat = qfeat_tmp
                return cover_sift_qfeat

        async def _check_cover(aid: str) -> None:
            try:
                cover_path = await asyncio.wait_for(jm_client.get_cover_path(aid, cfg), timeout=3.5)
                if cover_path and cover_path.is_file():
                    cover_img = load_image_from_bytes(cover_path.read_bytes())
                    matched_dhash = False
                    if query_image_sig is not None:
                        cover_sig = compute_visual_signature(cover_img)
                        vis_sim, dhash_sim, _ = visual_similarity_detail(query_image_sig, cover_sig)
                        if dhash_sim >= 78.0 and vis_sim >= 80.0:
                            visual_bonus_map[aid] = (14.0, "封面视觉高度一致")
                            matched_dhash = True
                        elif dhash_sim >= 70.0 and vis_sim >= 74.0:
                            visual_bonus_map[aid] = (6.0, "封面视觉相似")
                            matched_dhash = True
                    if not matched_dhash and query_img is not None:
                        qfeat = await _get_cover_qfeat()
                        if qfeat is not None:
                            from app.jm.page_verifier import match_query_to_page

                            ok_sift, _, _ = await asyncio.to_thread(match_query_to_page, qfeat, cover_img)
                            if ok_sift:
                                visual_bonus_map[aid] = (14.0, "封面视觉高度一致")
            except Exception:
                pass

        try:
            await asyncio.wait_for(asyncio.gather(*[_check_cover(aid) for aid in top_cover_ids]), timeout=4.2)
        except Exception:
            pass

    # Raw clue weight per normalized query, for tie-breaking without re-normalizing
    # inside the per-candidate loop.
    weight_by_norm: dict[str, float] = {}
    for _c in scoring_clues:
        _k = _norm_for_match(_c.query)
        if _k and _c.weight > weight_by_norm.get(_k, 0.0):
            weight_by_norm[_k] = _c.weight

    candidates: list[JmCandidate] = []
    for aid, raw in by_id.items():
        m_queries = matched_queries_map.get(aid, [])
        is_fb = aid in fallback_ids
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

        if is_fb:
            final_score = round(min(52.0, max(36.0, final_score)), 1)
            reasons = ["特征推测", *[r for r in reasons if r != "特征推测"]]

        ed_label, _ = classify_edition_label(
            str(raw.get("title") or "").strip(),
            [str(t) for t in (raw.get("tags") or [])],
        )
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
                is_fallback=is_fb,
                edition_label=ed_label,
                best_clue_weight=max(
                    (weight_by_norm.get(_norm_for_match(q), 0.0) for q in m_queries),
                    default=0.0,
                ),
            )
        )

    # When two candidates are the same work in different editions they tie on score;
    # prefer the Chinese/localised edition the user actually asked for instead of
    # letting album_id decide, which happily picks the raw Japanese release.
    candidates.sort(
        key=lambda c: (
            -c.score,
            c.is_fallback,
            -c.best_clue_weight,
            -classify_edition_label(c.title, c.tags)[1],
            -len(c.matched_queries),
            c.album_id,
        )
    )

    if candidates and candidates[0].score >= 62.0:
        strong = [c for c in candidates if c.score >= 38.0]
        if len(strong) >= 5:
            candidates = strong
        else:
            candidates = candidates[:max(5, len(strong))]

    return candidates[:max_candidates]


_EPISODE_EDITION_RE = re.compile(r"(?:第\s*\d+\s*[话話回章]|\bch\.?\s*\d+\b|\bchapter\s*\d+)", re.I)


def classify_edition_label(title: str, tags: list[str] | None = None) -> tuple[str, int]:
    """Classify comic edition (Chinese, Uncensored, Tankobon, Single Chapter, Raw) and preference weight."""
    combined = to_simplified(f"{title} {' '.join(tags or [])}").casefold()
    labels: list[str] = []
    weight = 0

    if any(tok in combined for tok in ("汉化", "翻译", "翻訳", "中文", "中国语", "chinese", "个人汉化", "机翻")):
        labels.append("中文汉化")
        weight += 3
    elif any(tok in combined for tok in ("日文", "生肉", "japanese", "raw")):
        labels.append("日文原版")

    if any(tok in combined for tok in ("无修", "去码", "uncensored", "decensored")):
        labels.append("无修正")
        weight += 1

    if any(tok in combined for tok in ("单行本", "合集", "全集", "总集篇")):
        labels.append("单行本")
        weight += 1
    elif _EPISODE_EDITION_RE.search(combined):
        labels.append("单话")
        weight -= 1

    return (" · ".join(labels[:2]), weight)


_EPISODE_NUM_RE = re.compile(r"(?:第\s*0*(\d+)\s*[话話回章]|\b(?:ch\.?|chapter|ep\.?)\s*0*(\d+)\b)", re.I)


def _extract_episode_num(title: str) -> str | None:
    """Extract normalized integer episode/chapter number string if present."""
    simp = to_simplified(title or "")
    m = _EPISODE_NUM_RE.search(simp)
    if not m:
        return None
    num = m.group(1) or m.group(2)
    return str(int(num)) if num and num.isdigit() else None


def normalize_work_group_key(title: str) -> str:
    """Compute canonical simplified work key with doujin/translation brackets stripped."""
    cleaned = strip_all_brackets_for_compare(title)
    simp = to_simplified(cleaned).casefold()
    simp = re.sub(r"第\s*0*(\d+)\s*[话回章]", r"ep\1", simp, flags=re.I)
    simp = re.sub(r"\b(?:ch\.?|chapter|ep\.?)\s*0*(\d+)\b", r"ep\1", simp, flags=re.I)
    simp = re.sub(r"(?:dl版|无修正|中国翻译|ai汉化|完整版)", "", simp, flags=re.I)
    return re.sub(r"[\W_]+", "", simp)


def _authors_compatible(a1: str, t1: str, a2: str, t2: str) -> bool:
    _, p1, _ = strip_doujin_brackets(t1)
    _, p2, _ = strip_doujin_brackets(t2)
    n1 = to_simplified(a1 or p1).casefold().strip()
    n2 = to_simplified(a2 or p2).casefold().strip()
    if _is_placeholder_author(n1) or _is_placeholder_author(n2):
        return True
    if n1 == n2 or (min(len(n1), len(n2)) >= 2 and (n1 in n2 or n2 in n1)):
        return True
    # A long, byte-identical work title is conclusive by itself. Catalogues spell the
    # same creator as romanisation in one upload and kanji/kana in another
    # (Hinasaki_Yo vs 雛咲葉), which no name-similarity threshold can bridge, but the
    # work title does not change spelling.
    w1 = normalize_work_group_key(t1)
    w2 = normalize_work_group_key(t2)
    if len(w1) >= 8 and w1 == w2:
        return True
    return fuzz.ratio(n1, n2) >= 82.0


def _episodes_compatible(t1: str, t2: str) -> bool:
    """Prevent distinct numbered episodes/chapters of the same series from collapsing together."""
    e1 = _extract_episode_num(t1)
    e2 = _extract_episode_num(t2)
    if e1 is not None and e2 is not None and e1 != e2:
        return False
    return True


def _trailing_part_num(wkey: str) -> str | None:
    m = re.search(r"(\d{1,3})$", wkey)
    return str(int(m.group(1))) if m else None


def _is_abbreviated_same_work(w1: str, w2: str) -> bool:
    """True when one work key is the other with a middle clause omitted (same part number)."""
    if not w1 or not w2 or w1 == w2:
        return False
    short, long = (w1, w2) if len(w1) <= len(w2) else (w2, w1)
    if len(short) < 12 or len(long) <= len(short):
        return False
    if _trailing_part_num(short) != _trailing_part_num(long):
        return False
    prefix = 0
    for a, b in zip(short, long):
        if a != b:
            break
        prefix += 1
    suffix = 0
    for a, b in zip(reversed(short), reversed(long)):
        if a != b:
            break
        suffix += 1
    return prefix >= 5 and suffix >= 6 and (prefix + suffix) >= len(short)


def group_candidate_versions(candidates: list[JmCandidate]) -> list[JmCandidate]:
    """Collapse sibling editions of the same comic under a primary card while prioritizing verified/Chinese editions."""
    if not candidates:
        return []

    # Flatten cleanly if called on an already-grouped list
    flat: list[JmCandidate] = []
    seen_ids: set[str] = set()
    for c in candidates:
        base = c.model_copy(deep=True)
        alts = list(base.alt_versions)
        base.alt_versions = []
        if base.album_id not in seen_ids:
            seen_ids.add(base.album_id)
            flat.append(base)
        for alt in alts:
            if alt.album_id not in seen_ids:
                seen_ids.add(alt.album_id)
                flat.append(
                    JmCandidate(
                        album_id=alt.album_id,
                        title=alt.title,
                        author=alt.author,
                        category=alt.category,
                        tags=list(alt.tags),
                        page_count=alt.page_count,
                        score=alt.score,
                        match_reasons=list(alt.match_reasons),
                        matched_queries=list(alt.matched_queries),
                        edition_label=alt.edition_label,
                        cover_url=alt.cover_url,
                        web_url=alt.web_url,
                        is_favorite=alt.is_favorite,
                        is_fallback=alt.is_fallback,
                        page_match=alt.page_match,
                    )
                )

    groups: list[list[JmCandidate]] = []
    group_keys: list[str] = []
    for cand in flat:
        if cand.is_fallback:
            groups.append([cand])
            group_keys.append("")
            continue
        wkey = normalize_work_group_key(cand.title)
        placed = False
        if len(wkey) >= 4:
            for idx, existing_key in enumerate(group_keys):
                if not existing_key:
                    continue
                rep = groups[idx][0]
                if not _authors_compatible(cand.author, cand.title, rep.author, rep.title):
                    continue
                if not all(_episodes_compatible(cand.title, m.title) for m in groups[idx]):
                    continue
                if (
                    wkey == existing_key
                    or (min(len(wkey), len(existing_key)) >= 5 and fuzz.ratio(wkey, existing_key) >= 90.0)
                    or _is_abbreviated_same_work(wkey, existing_key)
                ):
                    groups[idx].append(cand)
                    placed = True
                    break
        if not placed:
            groups.append([cand])
            group_keys.append(wkey)

    primaries: list[JmCandidate] = []
    for members in groups:
        def _member_sort_key(item: JmCandidate) -> tuple[int, float, int, int, str]:
            verified = 1 if (item.page_match and item.page_match.verified) else 0
            _, ed_w = classify_edition_label(item.title, item.tags)
            score_pref = round(item.score + (ed_w * 1.5 if not verified else ed_w * 0.2), 1)
            return (-verified, -score_pref, -ed_w, -(item.page_count or 0), item.album_id)

        members_sorted = sorted(members, key=_member_sort_key)
        winner = members_sorted[0].model_copy(deep=True)
        if not winner.edition_label:
            winner.edition_label, _ = classify_edition_label(winner.title, winner.tags)

        alt_list: list[AltVersion] = []
        for sib in members_sorted[1:]:
            sib_label = sib.edition_label or classify_edition_label(sib.title, sib.tags)[0]
            alt_list.append(
                AltVersion(
                    album_id=sib.album_id,
                    title=sib.title,
                    author=sib.author,
                    category=sib.category,
                    tags=list(sib.tags),
                    page_count=sib.page_count,
                    score=sib.score,
                    match_reasons=list(sib.match_reasons),
                    matched_queries=list(sib.matched_queries),
                    edition_label=sib_label,
                    cover_url=sib.cover_url,
                    web_url=sib.web_url,
                    is_favorite=sib.is_favorite,
                    is_fallback=sib.is_fallback,
                    page_match=sib.page_match,
                )
            )
            if winner.is_favorite is False and sib.is_favorite:
                winner.is_favorite = True
        winner.alt_versions = alt_list
        primaries.append(winner)

    primaries.sort(key=candidate_sort_key)
    return primaries


def candidate_sort_key(cand: JmCandidate) -> tuple[bool, float, bool, int, int, str]:
    """Canonical candidate ranking key.

    Verified pages win first, then score, then how complete/localised the edition is.
    Without the edition term, sibling releases of the same work tie on score and the
    winner is decided by album_id, which happily surfaces a raw Japanese scan over the
    Chinese edition the user is actually looking for.
    """
    is_verified = cand.page_match is not None and cand.page_match.verified
    _, edition_weight = classify_edition_label(cand.title, cand.tags)
    return (
        not is_verified,
        -cand.score,
        cand.is_fallback,
        # Clue confidence outranks edition completeness: a candidate matched by a
        # 1.318 clue is better evidence than one matched by a 1.239 neighbour, whereas
        # edition labels only say which release is nicer, not which work is correct.
        -cand.best_clue_weight,
        -edition_weight,
        -len(cand.matched_queries),
        cand.album_id,
    )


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


def collect_niche_creator_leads(
    all_clues: list[ExtractedClue],
    hits: list[UpstreamHit],
    existing_candidates: list[JmCandidate],
    hint_author: str = "",
    max_creators: int = 3,
) -> list[str]:
    """Gather creator/circle leads (including low-confidence hits) for niche catalog sweep."""
    leads: list[str] = []
    seen_norm: set[str] = set()

    def _try_add(raw: str) -> None:
        val = normalize_unicode(str(raw or "")).strip()
        if len(val) < 2 or _is_placeholder_author(val):
            return
        nk = to_simplified(val).casefold()
        if not nk or nk in seen_norm:
            return
        seen_norm.add(nk)
        leads.append(val)

    if hint_author:
        for part in re.split(r"[,，/\n]+", hint_author):
            _try_add(part)

    eh_catalogue_sweep = len({
        _norm_for_match(h.title) for h in hits if h.engine == "ehentai" and h.title
    }) >= 3

    for clue in sorted(all_clues, key=lambda c: -c.weight):
        if len(leads) >= max_creators:
            break
        if clue.kind not in ("author", "circle") or clue.weight < 0.62:
            continue
        if eh_catalogue_sweep:
            clue_engs = {
                e
                for e in (clue.source_engines or ([clue.source_engine] if clue.source_engine else []))
                if e
            }
            if clue_engs == {"ehentai"}:
                continue
        _try_add(clue.query)

    for hit in hits:
        if len(leads) >= max_creators:
            break
        if eh_catalogue_sweep and hit.engine == "ehentai":
            continue
        _try_add(hit.author)
        if len(leads) < max_creators:
            _try_add(hit.circle)

    for cand in existing_candidates[:4]:
        if len(leads) >= max_creators:
            break
        if cand.score < 45.0:
            continue
        _, bracket_author, _ = strip_doujin_brackets(cand.title)
        _try_add(cand.author or bracket_author)

    return leads[:max_creators]


async def expand_niche_author_candidates(
    creator_leads: list[str],
    existing_album_ids: set[str],
    jm_client: JmClientWrapper,
    cfg: AppConfig,
    *,
    favorite_ids: set[str] | None = None,
    search_cache: dict[str, list[dict[str, Any]]] | None = None,
    max_per_creator: int = 12,
    max_total: int = 12,
    hint_author: str = "",
) -> list[JmCandidate]:
    """Search JM for unverified creator leads and return un-scanned albums for page verification."""
    if not creator_leads:
        return []

    fav_set = favorite_ids or set()
    hint_norms = {
        to_simplified(normalize_unicode(part)).casefold()
        for part in re.split(r"[,，/\n]+", hint_author or "")
        if part.strip()
    }
    sem = asyncio.Semaphore(3)

    async def _fetch_one(creator: str) -> tuple[str, list[dict[str, Any]]]:
        cache_key = normalize_unicode(creator).casefold()
        if search_cache is not None and cache_key in search_cache:
            return creator, list(search_cache[cache_key])
        async with sem:
            if search_cache is not None and cache_key in search_cache:
                return creator, list(search_cache[cache_key])
            try:
                rows = await asyncio.wait_for(
                    jm_client.search(creator, cfg, page=1),
                    timeout=max(12, cfg.request_timeout),
                )
                if search_cache is not None:
                    search_cache[cache_key] = list(rows)
                return creator, rows
            except Exception:
                return creator, []

    results = await asyncio.gather(*(_fetch_one(c) for c in creator_leads))
    out: list[JmCandidate] = []
    seen_ids = set(existing_album_ids)

    for creator, rows in results:
        is_hinted = to_simplified(normalize_unicode(creator)).casefold() in hint_norms
        added_for_creator = 0
        for row in rows:
            if added_for_creator >= max_per_creator or len(out) >= max_total:
                break
            aid = str(row.get("album_id") or "").strip()
            if not aid or aid in seen_ids:
                continue
            seen_ids.add(aid)
            added_for_creator += 1
            title = str(row.get("title") or "").strip()
            tags = [str(t) for t in (row.get("tags") or [])[:10]]
            ed_label, _ = classify_edition_label(title, tags)
            out.append(
                JmCandidate(
                    album_id=aid,
                    title=title,
                    author=str(row.get("author") or "").strip(),
                    category=str(row.get("category") or "").strip(),
                    tags=tags,
                    page_count=row.get("page_count"),
                    score=58.0 if is_hinted else 48.0,
                    match_reasons=["指定画师/社团检索"] if is_hinted else ["画师顺藤摸瓜候选"],
                    matched_queries=[creator],
                    cover_url=f"/api/jm/cover/{aid}",
                    web_url=build_jm_web_url(aid, cfg),
                    is_favorite=(aid in fav_set),
                    is_fallback=False,
                    edition_label=ed_label,
                )
            )
        if len(out) >= max_total:
            break

    return out
