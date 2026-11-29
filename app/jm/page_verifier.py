"""Inner-page content verification using SIFT/ORB geometric matching, OCR, and optional VLM fallback."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import io
from pathlib import Path
import time
from typing import Any

import cv2
import numpy as np
from PIL import Image
from rapidfuzz import fuzz

from app.config import AppConfig
from app.engines.models import JmCandidate, PageMatchInfo
from app.engines.ocr import ocr_image_text_lines
from app.engines.vlm import verify_page_pair_with_vlm
from app.jm.clue_extractor import to_simplified
from app.jm.matcher import candidate_sort_key


@dataclass
class QueryVisualFeatures:
    """Precomputed local invariant descriptors and dialogue cues for the query crop."""

    width: int
    height: int
    method: str
    keypoints: Any
    descriptors: Any
    ocr_lines: list[str] = field(default_factory=list)
    flipped_keypoints: Any = None
    flipped_descriptors: Any = None


@dataclass
class _NearMiss:
    """Candidate page retained briefly in RAM for OCR/VLM fallback verification."""

    inliers: int
    page_no: int
    chapter_id: str
    chapter_title: str
    image: Image.Image


def apply_page_match_to_candidate(cand: Any, info: PageMatchInfo) -> None:
    """Update score, reasons, and verification payload uniformly when a page match is recorded."""
    cand.page_match = info
    if info.verified:
        boost = 100.0 if info.method == "visual" and info.confidence >= 88.0 else 99.5
        cand.score = max(cand.score, boost)
        reason = f"内页实锤 · 第 {info.page_index} 页"
        cand.match_reasons = [reason, *[r for r in cand.match_reasons if not r.startswith("内页实锤")]]
        if hasattr(cand, "is_fallback"):
            cand.is_fallback = False


def _to_gray_resized(img: Image.Image, max_side: int) -> np.ndarray:
    gray = img.convert("L")
    w, h = gray.size
    longest = max(w, h)
    if longest > max_side and longest > 0:
        scale = max_side / float(longest)
        gray = gray.resize((max(32, int(w * scale)), max(32, int(h * scale))), Image.Resampling.LANCZOS)
    return np.asarray(gray, dtype=np.uint8)


def _to_rootsift(des: np.ndarray) -> np.ndarray:
    """Apply RootSIFT normalization (L1 normalize + sqrt) to float32 SIFT descriptors."""
    if des is None or len(des) == 0:
        return des
    arr = des.astype(np.float32, copy=False)
    l1 = arr.sum(axis=1, keepdims=True) + 1e-7
    return np.sqrt(np.maximum(arr / l1, 0.0))


def _extract_descriptors(gray: np.ndarray, force_method: str | None = None) -> tuple[str, Any, Any]:
    if force_method != "orb":
        sift = cv2.SIFT_create(nfeatures=1000)
        kp, des = sift.detectAndCompute(gray, None)
        if des is not None and len(kp) >= 12:
            return "sift", kp, _to_rootsift(des)
        if force_method == "sift":
            return "sift", kp, _to_rootsift(des) if des is not None else des

    orb = cv2.ORB_create(nfeatures=1200)
    kp, des = orb.detectAndCompute(gray, None)
    return "orb", kp, des


def prepare_query_features(
    query_img: Image.Image,
    query_ocr_lines: list[str] | None = None,
) -> QueryVisualFeatures:
    """Extract RootSIFT (with ORB fallback) and horizontal-mirror descriptors for the query image."""
    gray = _to_gray_resized(query_img, max_side=960)
    method, kp, des = _extract_descriptors(gray)
    flipped_kp: Any = None
    flipped_des: Any = None
    if method == "sift" and kp is not None and len(kp) >= 12:
        flipped_gray = cv2.flip(gray, 1)
        _, f_kp, f_des = _extract_descriptors(flipped_gray, force_method="sift")
        if f_des is not None and f_kp is not None and len(f_kp) >= 12:
            flipped_kp, flipped_des = f_kp, f_des

    clean_lines: list[str] = []
    for line in query_ocr_lines or []:
        s = to_simplified(str(line or "").strip())
        if len(s) >= 4 and s not in clean_lines:
            clean_lines.append(s)
    h, w = gray.shape[:2]
    return QueryVisualFeatures(
        width=w,
        height=h,
        method=method,
        keypoints=kp,
        descriptors=des,
        ocr_lines=clean_lines[:10],
        flipped_keypoints=flipped_kp,
        flipped_descriptors=flipped_des,
    )


def _is_valid_homography(
    H: np.ndarray,
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
) -> bool:
    """Reject degenerate or collinear homographies caused by speech-bubble frame lines."""
    if H is None or H.shape != (3, 3):
        return False
    det_linear = float(np.linalg.det(H[:2, :2]))
    if not (0.03 <= abs(det_linear) <= 35.0):
        return False

    corners = np.array(
        [[0.0, 0.0], [float(src_w), 0.0], [float(src_w), float(src_h)], [0.0, float(src_h)]],
        dtype=np.float32,
    ).reshape(-1, 1, 2)
    projected = cv2.perspectiveTransform(corners, H)
    if projected is None or projected.shape != (4, 1, 2) or not np.isfinite(projected).all():
        return False

    pts = projected.reshape(4, 2)
    contour = pts.astype(np.float32)
    if not cv2.isContourConvex(contour):
        return False

    area = abs(float(cv2.contourArea(contour)))
    if area < 0.012 * float(max(1, dst_w * dst_h)) or area > 4.5 * float(max(1, dst_w * dst_h)):
        return False

    edge_lengths = [float(np.linalg.norm(pts[(i + 1) % 4] - pts[i])) for i in range(4)]
    if min(edge_lengths) < 16.0:
        return False
    return True


def _match_des_pair(
    q_kp: Any,
    q_des: Any,
    p_kp: Any,
    p_des: Any,
    src_w: int,
    src_h: int,
    pw: int,
    ph: int,
    method: str,
) -> tuple[bool, int, float]:
    if q_des is None or len(q_des) < 8 or p_des is None or len(p_kp) < 10:
        return False, 0, 0.0

    norm = cv2.NORM_L2 if method == "sift" else cv2.NORM_HAMMING
    ratio_thresh = 0.72 if method == "sift" else 0.75
    matcher = cv2.BFMatcher(norm)
    pairs = matcher.knnMatch(q_des, p_des, k=2)

    good = []
    for pair in pairs:
        if len(pair) == 2 and pair[0].distance < ratio_thresh * pair[1].distance:
            good.append(pair[0])

    if len(good) < 12:
        return False, 0, 0.0

    src_pts = np.float32([q_kp[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst_pts = np.float32([p_kp[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
    if H is None or mask is None:
        return False, 0, 0.0

    inliers = int(mask.ravel().sum())
    if not _is_valid_homography(H, src_w, src_h, pw, ph):
        return False, 0, 0.0

    inlier_ratio = inliers / float(len(good))
    verified = (inliers >= 26 and inlier_ratio >= 0.40) or (inliers >= 34 and inlier_ratio >= 0.26)
    conf = min(99.5, round(72.0 + inliers * 0.7 + inlier_ratio * 12.0, 1)) if verified else min(
        68.0, round(inliers * 3.0, 1)
    )
    return verified, inliers, conf


def match_query_to_page(
    qfeat: QueryVisualFeatures,
    page_img: Image.Image,
) -> tuple[bool, int, float]:
    """Compare query descriptors (plus horizontal mirror fallback) against a single comic page in memory."""
    if qfeat.descriptors is None or len(qfeat.descriptors) < 8:
        return False, 0, 0.0

    gray = _to_gray_resized(page_img, max_side=1080)
    ph, pw = gray.shape[:2]
    _, p_kp, p_des = _extract_descriptors(gray, force_method=qfeat.method)
    if p_des is None or len(p_kp) < 10:
        return False, 0, 0.0

    verified, inliers, conf = _match_des_pair(
        qfeat.keypoints,
        qfeat.descriptors,
        p_kp,
        p_des,
        qfeat.width,
        qfeat.height,
        pw,
        ph,
        qfeat.method,
    )
    if not verified and qfeat.flipped_descriptors is not None and qfeat.flipped_keypoints is not None:
        f_ver, f_inl, f_conf = _match_des_pair(
            qfeat.flipped_keypoints,
            qfeat.flipped_descriptors,
            p_kp,
            p_des,
            qfeat.width,
            qfeat.height,
            pw,
            ph,
            qfeat.method,
        )
        if f_ver or f_inl > inliers or (f_inl == inliers and f_conf > conf):
            return f_ver, f_inl, f_conf
    return verified, inliers, conf


def select_page_indices(
    total_pages: int,
    mode: str = "auto",
    already_scanned: set[int] | None = None,
    pass_num: int = 1,
) -> list[int]:
    """Select 0-based page indices with early pages first followed by evenly interleaved coverage."""
    if total_pages <= 0:
        return []
    seen = already_scanned or set()

    if mode == "full" or total_pages <= 45:
        ordered: list[int] = []
        front = min(6, total_pages)
        for i in range(front):
            ordered.append(i)
        # Sweep the interior outward from the middle. Under a tight per-candidate
        # budget only the first few batches run, so reaching mid-book pages early
        # matters more than walking every 4th page in reading order.
        if total_pages > front:
            mid = (front + total_pages - 1) / 2.0
            span = np.linspace(
                front, total_pages - 1, num=min(total_pages - front, 14), dtype=int
            ).tolist()
            span.sort(key=lambda x: abs(x - mid))
            for i in span:
                if i not in ordered:
                    ordered.append(i)
        for i in range(total_pages):
            if i not in ordered:
                ordered.append(i)
        return [i for i in ordered if i not in seen]

    if pass_num == 1:
        picked: list[int] = []
        front = min(8, total_pages)
        for i in range(front):
            if i not in seen:
                picked.append(i)
        rem_slots = max(1, 42 - len(picked))
        if total_pages > front:
            span = np.linspace(front, total_pages - 1, num=min(rem_slots, total_pages - front), dtype=int)
            # Order the interior sweep outward from mid-book. A tight per-candidate
            # budget only covers the first few batches, so an interior-page query must
            # reach the middle before the budget runs out. The element set is
            # unchanged, only the visiting order.
            mid = (front + total_pages - 1) / 2.0
            for idx in sorted(span.tolist(), key=lambda x: abs(x - mid)):
                if idx not in picked and idx not in seen:
                    picked.append(idx)
        return picked

    # Pass 2 dense refinement on unvisited interior pages
    unseen = [i for i in range(total_pages) if i not in seen]
    if not unseen:
        return []
    if len(unseen) <= 40:
        return unseen
    positions = np.linspace(0, len(unseen) - 1, num=40, dtype=int)
    out: list[int] = []
    for pos in positions.tolist():
        val = unseen[pos]
        if val not in out:
            out.append(val)
    return out


def _save_match_thumbnail(
    page_img: Image.Image,
    thumbs_dir: Path,
    job_id: str,
    album_id: str,
    page_index: int,
) -> str:
    """Persist ONLY the verified match page thumbnail as compressed JPEG."""
    safe_job = "".join(ch for ch in (job_id or "manual") if ch.isalnum() or ch in ("_", "-"))[:24] or "manual"
    safe_aid = "".join(ch for ch in str(album_id) if ch.isdigit()) or "0"
    filename = f"match_{safe_job}_{safe_aid}_p{page_index}.jpg"
    dest = thumbs_dir / filename
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    work = page_img.convert("RGB")
    work.thumbnail((720, 720), Image.Resampling.LANCZOS)
    tmp = dest.with_suffix(".tmp.jpg")
    work.save(tmp, format="JPEG", quality=82)
    tmp.replace(dest)
    return f"/api/thumb/{filename}"


def _make_side_by_side_bytes(query_img: Image.Image, page_img: Image.Image) -> bytes:
    left = query_img.convert("RGB")
    right = page_img.convert("RGB")
    target_h = 640
    lw = max(120, int(left.width * (target_h / max(1, left.height))))
    rw = max(120, int(right.width * (target_h / max(1, right.height))))
    left_r = left.resize((min(640, lw), target_h), Image.Resampling.LANCZOS)
    right_r = right.resize((min(640, rw), target_h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (left_r.width + right_r.width + 12, target_h), (24, 24, 28))
    canvas.paste(left_r, (0, 0))
    canvas.paste(right_r, (left_r.width + 12, 0))
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=84)
    return buf.getvalue()


def _check_ocr_line_overlap(query_lines: list[str], page_img: Image.Image) -> tuple[bool, float, str]:
    """Compare Wave-1 dialogue OCR lines against a candidate inner page."""
    if not query_lines:
        return False, 0.0, ""
    page_lines = ocr_image_text_lines(page_img)
    if not page_lines:
        return False, 0.0, ""
    norm_page = [to_simplified(ln) for ln in page_lines if len(ln.strip()) >= 3]
    if not norm_page:
        return False, 0.0, ""

    matched_lines: list[str] = []
    best_sim = 0.0
    for qline in query_lines:
        if len(qline) < 4:
            continue
        top = max((fuzz.partial_ratio(qline, pl) for pl in norm_page), default=0.0)
        best_sim = max(best_sim, top)
        if top >= 82.0:
            matched_lines.append(qline)
    if len(matched_lines) >= 2 or (len(matched_lines) == 1 and len(matched_lines[0]) >= 12 and best_sim >= 88.0):
        conf = min(90.0, 74.0 + len(matched_lines) * 6.0)
        return True, conf, f"台词交叉吻合 ({matched_lines[0][:16]})"
    return False, 0.0, ""


async def _collect_album_pages(
    album_id: str,
    jm_client: Any,
    cfg: AppConfig,
    mode: str,
) -> list[tuple[str, str, Any]]:
    """Expand an album into ordered (chapter_id, chapter_title, image_detail) tuples."""
    if not hasattr(jm_client, "get_album_chapters") or not hasattr(jm_client, "get_photo_images"):
        return []
    try:
        chapters = await asyncio.wait_for(jm_client.get_album_chapters(album_id, cfg), timeout=12.0)
    except Exception:
        return []
    if not chapters:
        return []

    if mode != "full" and len(chapters) > 16:
        max_ch = 16
        sampled = list(chapters[:3])
        rest = chapters[3:]
        step_idx = np.linspace(0, len(rest) - 1, num=max_ch - 3, dtype=int)
        for i in step_idx.tolist():
            if rest[i] not in sampled:
                sampled.append(rest[i])
        chapters = sampled

    ch_sem = asyncio.Semaphore(4)

    async def _fetch_ch(ch: dict[str, Any]) -> tuple[str, str, list[Any]]:
        pid = str(ch.get("photo_id") or "")
        title = str(ch.get("title") or "")
        if not pid:
            return pid, title, []
        async with ch_sem:
            try:
                imgs = await asyncio.wait_for(jm_client.get_photo_images(pid, cfg), timeout=10.0)
                return pid, title, imgs or []
            except Exception:
                return pid, title, []

    ch_results = await asyncio.gather(*[_fetch_ch(ch) for ch in chapters])
    flat: list[tuple[str, str, Any]] = []
    for pid, ch_title, imgs in ch_results:
        for img_detail in imgs:
            flat.append((pid, ch_title, img_detail))
    return flat


async def verify_single_album(
    album_id: str,
    query_img: Image.Image,
    qfeat: QueryVisualFeatures,
    jm_client: Any,
    cfg: AppConfig,
    thumbs_dir: Path,
    job_id: str = "manual",
    mode: str = "auto",
    pass_num: int = 1,
    scanned_indices: set[int] | None = None,
    deadline: float | None = None,
    cached_pages: list[tuple[str, str, Any]] | None = None,
    on_progress: Callable[[int, int, str], Awaitable[None]] | None = None,
) -> tuple[PageMatchInfo, list[tuple[str, str, Any]]]:
    """Scan selected pages of one candidate JM album in memory and return verification metadata."""
    seen = scanned_indices if scanned_indices is not None else set()
    pages = cached_pages if cached_pages is not None else await _collect_album_pages(album_id, jm_client, cfg, mode)
    total_pages = len(pages)
    if total_pages == 0:
        return PageMatchInfo(verified=False, method="none", total_pages=0, scanned_pages=len(seen)), pages

    target_indices = select_page_indices(total_pages, mode=mode, already_scanned=seen, pass_num=pass_num)
    if not target_indices:
        return PageMatchInfo(verified=False, method="none", total_pages=total_pages, scanned_pages=len(seen)), pages

    near_misses: list[_NearMiss] = []
    ocr_fallback_misses: list[_NearMiss] = []
    short_samples: list[_NearMiss] = []
    batch_size = 4
    sift_sem = asyncio.Semaphore(3)
    next_fetch_task: asyncio.Task[list[Any]] | None = None

    def _deadline_expired() -> bool:
        return deadline is not None and time.monotonic() > deadline

    async def _fetch_batch(batch_indices: list[int]) -> list[Any]:
        return await asyncio.gather(
            *[
                asyncio.wait_for(jm_client.fetch_page_image(pages[idx][2], cfg), timeout=9.0)
                for idx in batch_indices
            ],
            return_exceptions=True,
        )

    async def _match_one(idx: int, page_res: Any) -> tuple[int, Any, bool, int, float]:
        if not isinstance(page_res, Image.Image):
            return idx, page_res, False, 0, 0.0
        async with sift_sem:
            try:
                ver, inl, conf = await asyncio.wait_for(
                    asyncio.to_thread(match_query_to_page, qfeat, page_res),
                    timeout=12.0,
                )
                return idx, page_res, ver, inl, conf
            except Exception:
                return idx, page_res, False, 0, 0.0

    async def _cancel_prefetch() -> None:
        nonlocal next_fetch_task
        if next_fetch_task is not None:
            if not next_fetch_task.done():
                next_fetch_task.cancel()
            try:
                await next_fetch_task
            except (asyncio.CancelledError, Exception):
                pass
            next_fetch_task = None

    batches = [target_indices[i : i + batch_size] for i in range(0, len(target_indices), batch_size)]

    try:
        if batches and not _deadline_expired():
            next_fetch_task = asyncio.create_task(_fetch_batch(batches[0]))

        for bi, batch in enumerate(batches):
            if _deadline_expired() or next_fetch_task is None:
                break
            fetched = await next_fetch_task
            next_fetch_task = None

            if bi + 1 < len(batches) and not _deadline_expired():
                next_fetch_task = asyncio.create_task(_fetch_batch(batches[bi + 1]))

            match_results = await asyncio.gather(
                *[_match_one(idx, page_res) for idx, page_res in zip(batch, fetched)]
            )

            for idx, page_res, verified, inliers, conf in match_results:
                seen.add(idx)
                if not isinstance(page_res, Image.Image):
                    continue
                ch_id, ch_title, _ = pages[idx]
                page_no = idx + 1

                if verified:
                    await _cancel_prefetch()
                    thumb_url = await asyncio.wait_for(
                        asyncio.to_thread(_save_match_thumbnail, page_res, thumbs_dir, job_id, album_id, page_no),
                        timeout=8.0,
                    )
                    note = f"{ch_title} · 第 {page_no} 页" if (ch_title and len(pages) > 1 and ch_id != album_id) else f"第 {page_no} 页"
                    return (
                        PageMatchInfo(
                            verified=True,
                            method="visual",
                            chapter_id=ch_id,
                            page_index=page_no,
                            total_pages=total_pages,
                            scanned_pages=len(seen),
                            inliers=inliers,
                            confidence=conf,
                            match_thumb_url=thumb_url,
                            note=note,
                        ),
                        pages,
                    )

                if inliers >= 10:
                    near_misses.append(_NearMiss(inliers, page_no, ch_id, ch_title, page_res))
                    near_misses.sort(key=lambda item: -item.inliers)
                    near_misses = near_misses[:2]
                elif qfeat.ocr_lines and inliers >= 5:
                    ocr_fallback_misses.append(_NearMiss(inliers, page_no, ch_id, ch_title, page_res))
                    ocr_fallback_misses.sort(key=lambda item: -item.inliers)
                    ocr_fallback_misses = ocr_fallback_misses[:2]
                elif qfeat.ocr_lines and len(pages) <= 8 and len(short_samples) < 3:
                    short_samples.append(_NearMiss(inliers, page_no, ch_id, ch_title, page_res))

            if on_progress:
                await on_progress(len(seen), total_pages, "scanning")

        await _cancel_prefetch()

        # OCR dialogue fallback (only while within budget)
        ocr_pool = near_misses or ocr_fallback_misses or (short_samples if len(pages) <= 8 else [])
        if qfeat.ocr_lines and ocr_pool and not _deadline_expired():
            for cand_page in ocr_pool:
                if _deadline_expired():
                    break
                try:
                    ok_ocr, ocr_conf, ocr_note = await asyncio.wait_for(
                        asyncio.to_thread(_check_ocr_line_overlap, qfeat.ocr_lines, cand_page.image),
                        timeout=12.0,
                    )
                except Exception:
                    ok_ocr, ocr_conf, ocr_note = False, 0.0, ""
                if ok_ocr:
                    thumb_url = await asyncio.wait_for(
                        asyncio.to_thread(_save_match_thumbnail, cand_page.image, thumbs_dir, job_id, album_id, cand_page.page_no),
                        timeout=8.0,
                    )
                    return (
                        PageMatchInfo(
                            verified=True,
                            method="ocr",
                            chapter_id=cand_page.chapter_id,
                            page_index=cand_page.page_no,
                            total_pages=total_pages,
                            scanned_pages=len(seen),
                            inliers=cand_page.inliers,
                            confidence=ocr_conf,
                            match_thumb_url=thumb_url,
                            note=f"第 {cand_page.page_no} 页 · {ocr_note}",
                        ),
                        pages,
                    )

        # VLM side-by-side fallback when key configured and geometry had a plausible near-miss
        if cfg.vlm_api_key.strip() and near_misses and not _deadline_expired():
            cand_page = near_misses[0]
            comp_bytes = await asyncio.wait_for(
                asyncio.to_thread(_make_side_by_side_bytes, query_img, cand_page.image),
                timeout=8.0,
            )
            ok_vlm, vlm_conf, vlm_reason = await verify_page_pair_with_vlm(comp_bytes, cfg)
            if ok_vlm:
                thumb_url = await asyncio.wait_for(
                    asyncio.to_thread(_save_match_thumbnail, cand_page.image, thumbs_dir, job_id, album_id, cand_page.page_no),
                    timeout=8.0,
                )
                return (
                    PageMatchInfo(
                        verified=True,
                        method="vlm",
                        chapter_id=cand_page.chapter_id,
                        page_index=cand_page.page_no,
                        total_pages=total_pages,
                        scanned_pages=len(seen),
                        inliers=cand_page.inliers,
                        confidence=vlm_conf,
                        match_thumb_url=thumb_url,
                        note=f"第 {cand_page.page_no} 页 · {vlm_reason or 'VLM对比确认'}",
                    ),
                    pages,
                )

        best_inl = near_misses[0].inliers if near_misses else (ocr_fallback_misses[0].inliers if ocr_fallback_misses else 0)
        return (
            PageMatchInfo(
                verified=False,
                method="none",
                total_pages=total_pages,
                scanned_pages=len(seen),
                inliers=best_inl,
                confidence=0.0,
            ),
            pages,
        )
    finally:
        await _cancel_prefetch()
        near_misses.clear()
        ocr_fallback_misses.clear()
        short_samples.clear()


async def verify_candidates_pages(
    candidates: list[JmCandidate],
    query_img: Image.Image,
    query_ocr_lines: list[str],
    jm_client: Any,
    cfg: AppConfig,
    thumbs_dir: Path,
    job_id: str,
    on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> list[JmCandidate]:
    """Verify Top-N candidates' inner pages within budget and promote verified matches."""
    if not candidates or not hasattr(jm_client, "fetch_page_image"):
        return candidates

    qfeat = await asyncio.wait_for(
        asyncio.to_thread(prepare_query_features, query_img, query_ocr_lines),
        timeout=12.0,
    )
    top_n = max(1, min(int(cfg.page_verify_top_n), len(candidates)))
    targets = [c for c in candidates if not c.is_fallback][:top_n]
    if not targets:
        targets = candidates[: min(3, len(candidates))]

    budget = max(15, int(cfg.page_verify_budget_sec))
    if max((c.score for c in targets), default=0.0) < 50.0:
        targets = targets[: min(2, len(targets))]
        budget = min(budget, 18)
    deadline = time.monotonic() + float(budget)
    scanned_map: dict[str, set[int]] = {}
    pages_cache: dict[str, list[tuple[str, str, Any]]] = {}
    visual_hits = 0

    async def _verify_one(cand: JmCandidate, pass_num: int, step_deadline: float | None = None) -> PageMatchInfo:
        aid = cand.album_id
        scanned = scanned_map.setdefault(aid, set())

        async def _prog(cur: int, tot: int, st: str) -> None:
            if on_progress:
                await on_progress({"album_id": aid, "scanned": cur, "total": tot, "status": st})

        info, pages = await verify_single_album(
            album_id=aid,
            query_img=query_img,
            qfeat=qfeat,
            jm_client=jm_client,
            cfg=cfg,
            thumbs_dir=thumbs_dir,
            job_id=job_id,
            mode="auto",
            pass_num=pass_num,
            scanned_indices=scanned,
            deadline=step_deadline if step_deadline is not None else deadline,
            cached_pages=pages_cache.get(aid),
            on_progress=_prog,
        )
        pages_cache[aid] = pages
        apply_page_match_to_candidate(cand, info)
        if on_progress:
            await on_progress(
                {
                    "album_id": aid,
                    "scanned": info.scanned_pages,
                    "total": info.total_pages,
                    "status": "verified" if info.verified else "done",
                    "page_index": info.page_index,
                }
            )
        return info

    # Pass 1 across Top-N unique candidates with fair soft per-candidate time caps
    for idx, cand in enumerate(targets):
        now = time.monotonic()
        if now > deadline:
            break
        remaining = max(0.0, deadline - now)
        rem_count = max(1, len(targets) - idx)
        cand_budget = max(7.0, remaining / rem_count)
        cand_deadline = min(deadline, now + cand_budget)
        info = await _verify_one(cand, pass_num=1, step_deadline=cand_deadline)
        if info.verified and info.method == "visual":
            visual_hits += 1
            has_close_tie = idx + 1 < len(targets) and targets[idx + 1].score >= 80.0
            if visual_hits >= 2 or (info.confidence >= 90.0 and not has_close_tie):
                break

    # Pass 2 dense sampling across ALL long albums (>45 pages) while budget remains
    any_verified = any(c.page_match and c.page_match.verified for c in targets)
    if not any_verified and time.monotonic() + 5.0 < deadline:
        long_targets = [c for c in targets if len(pages_cache.get(c.album_id, [])) > 45]
        for cand in long_targets:
            if time.monotonic() > deadline:
                break
            info = await _verify_one(cand, pass_num=2)
            if info.verified:
                break

    candidates.sort(key=candidate_sort_key)
    return candidates
