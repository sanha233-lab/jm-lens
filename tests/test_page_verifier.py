"""Unit and integration tests for Wave 3 inner-page verification and multi-version grouping."""

from __future__ import annotations

import io
import math
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from app.config import AppConfig, ConfigManager
from app.engines.models import EngineResult, JmCandidate, PageMatchInfo, UpstreamHit
from app.jm.client import unscramble_jm_image
from app.jm.matcher import classify_edition_label, group_candidate_versions
from app.jm.page_verifier import (
    match_query_to_page,
    prepare_query_features,
    select_page_indices,
)
from app.server import create_app
from app.storage import StorageManager


def _make_rich_comic_page(seed: int = 1, w: int = 720, h: int = 1020) -> Image.Image:
    """Create a deterministic detailed illustration with distinct local keypoints."""
    rng = np.random.default_rng(seed)
    img = Image.new("RGB", (w, h), (245, 245, 242))
    draw = ImageDraw.Draw(img)

    # Borders for 2x2 panel grid
    draw.rectangle([28, 28, 350, 490], outline=(20, 20, 20), width=5)
    draw.rectangle([370, 28, 692, 490], outline=(20, 20, 20), width=5)
    draw.rectangle([28, 510, 692, 990], outline=(20, 20, 20), width=5)

    # Deterministic asymmetric screentone + line-art polygons/arcs inside panels
    for _ in range(90):
        px = int(rng.integers(45, w - 45))
        py = int(rng.integers(45, h - 45))
        r = int(rng.integers(8, 34))
        col = tuple(int(c) for c in rng.integers(20, 180, size=3))
        if rng.random() > 0.5:
            draw.polygon([(px, py), (px + r, py + r // 2), (px - r // 3, py + r)], outline=col, fill=None)
        else:
            draw.ellipse([px - r // 2, py - r // 3, px + r, py + r // 2], outline=col, width=2)

    # Seed-dependent diagonal hair/shading strokes in top-left panel (unique geometry per seed)
    step = 11 + (seed % 5) * 3
    shift_x = (seed % 11) * 7
    shift_y = (seed % 9) * 8
    if seed % 2 == 0:
        for k in range(0, 180, step):
            draw.line([(60 + k, 70 + shift_y), (310 - shift_x, 140 + k)], fill=(30, 30, 30), width=2)
            draw.line([(310 - k, 110), (75 + shift_x, 430 - k)], fill=(60, 40, 90), width=2)
    else:
        for k in range(20, 260, step + 4):
            draw.arc([50 + shift_x, 60 + k // 2, 240, 180 + k], start=15, end=230, fill=(25, 45, 85), width=2)
            draw.rectangle([70 + k // 3, 90, 160 + k // 2, 360 - k // 3], outline=(40, 40, 40), width=2)

    # Original Japanese speech bubble in top-left panel
    draw.ellipse([210, 65, 325, 165], fill=(255, 255, 255), outline=(10, 10, 10), width=3)
    draw.line([(235, 95), (300, 95)], fill=(15, 15, 15), width=3)
    draw.line([(245, 120), (295, 120)], fill=(15, 15, 15), width=3)
    return img


def _scramble_like_jm(img: Image.Image, num: int) -> Image.Image:
    """Invert unscramble_jm_image to simulate JM CDN's scrambled raw strip layout."""
    w, h = img.size
    scrambled = Image.new("RGB", (w, h))
    over = h % num
    for i in range(num):
        move = math.floor(h / num)
        y_src = h - (move * (i + 1)) - over
        y_dst = move * i
        if i == 0:
            move += over
        else:
            y_dst += over
        scrambled.paste(img.crop((0, y_dst, w, y_dst + move)), (0, y_src, w, y_src + move))
    return scrambled


def test_unscramble_jm_image_exact_roundtrip():
    orig = _make_rich_comic_page(seed=7, w=480, h=507)
    scrambled = _scramble_like_jm(orig, num=10)
    assert np.any(np.asarray(orig) != np.asarray(scrambled))
    restored = unscramble_jm_image(scrambled, num=10)
    diff = np.abs(np.asarray(orig, dtype=np.int16) - np.asarray(restored, dtype=np.int16)).max()
    assert diff == 0


def test_sift_matches_cropped_translated_panel_and_rejects_unrelated():
    raw_page = _make_rich_comic_page(seed=42)
    other_page = _make_rich_comic_page(seed=999)

    # Crop single panel (top-left), resize 0.72x, and overwrite the speech bubble region (different translation!)
    crop = raw_page.crop((32, 32, 348, 488))
    crop = crop.resize((int(crop.width * 0.72), int(crop.height * 0.72)), Image.Resampling.LANCZOS)
    cdraw = ImageDraw.Draw(crop)
    cdraw.ellipse([int(crop.width * 0.56), 24, int(crop.width * 0.90), 96], fill=(255, 255, 255), outline=(0, 0, 0), width=2)
    cdraw.text((int(crop.width * 0.62), 48), "CN!", fill=(0, 0, 0))

    qfeat = prepare_query_features(crop)
    ok_hit, inliers_hit, conf_hit = match_query_to_page(qfeat, raw_page)
    ok_neg, inliers_neg, _ = match_query_to_page(qfeat, other_page)

    assert ok_hit is True
    assert inliers_hit >= 18
    assert conf_hit >= 80.0
    assert ok_neg is False
    assert inliers_neg < 18


def test_select_page_indices_tiered_and_deduplicated():
    short = select_page_indices(30, mode="auto")
    assert len(short) == 30
    assert set(short) == set(range(30))
    assert short[:6] == [0, 1, 2, 3, 4, 5]

    p1 = select_page_indices(200, mode="auto", pass_num=1)
    assert len(p1) <= 42
    assert 0 in p1 and 199 in p1
    seen = set(p1)
    p2 = select_page_indices(200, mode="auto", already_scanned=seen, pass_num=2)
    assert len(p2) == 40
    assert not (seen & set(p2))

    full = select_page_indices(200, mode="full")
    assert len(full) == 200
    assert set(full) == set(range(200))


def test_select_page_indices_reaches_interior_pages_early():
    """A tight per-candidate budget must reach interior pages, not only the opening spread.

    Regression: for a 33-page album the old order put index 16 at position 23,
    so the ~7.5s per-candidate budget only scanned the first two batches
    (pages 1-12) and an interior-page query was never compared at all.
    """
    order = select_page_indices(33, mode="auto")
    assert set(order) == set(range(33))
    assert order[:6] == [0, 1, 2, 3, 4, 5]
    # Index 16 must land inside the first three 4-page batches.
    assert order.index(16) < 12


def test_group_candidate_versions_prioritizes_verified_and_chinese():
    ed_cn, w_cn = classify_edition_label("[メツブシ] デコ×デコ [中国翻訳]", ["漢化"])
    ed_raw, w_raw = classify_edition_label("[メツブシ] デコ×デコ [DL版]", [])
    assert ed_cn == "中文汉化"
    assert w_cn > w_raw

    c_raw = JmCandidate(album_id="1090172", title="[メツブシ] デコ×デコ [DL版]", author="メツブシ", score=86.0)
    c_cn = JmCandidate(album_id="1017578", title="[メツブシ] デコ×デコ [中国翻訳]", author="メツブシ", score=85.5, tags=["漢化"])
    c_other = JmCandidate(album_id="111111", title="[メツブシ] ワンショットアンダーパピー", author="メツブシ", score=84.0)

    # Unverified tie: Chinese edition wins primary slot over nearly equal Raw edition
    grouped = group_candidate_versions([c_raw, c_cn, c_other])
    assert len(grouped) == 2
    assert grouped[0].album_id == "1017578"
    assert [a.album_id for a in grouped[0].alt_versions] == ["1090172"]

    # Verified sibling beats everything even if unverified score was close
    c_raw.page_match = PageMatchInfo(verified=True, method="visual", page_index=7, total_pages=22, inliers=30, confidence=95.0)
    c_raw.score = 100.0
    grouped2 = group_candidate_versions([c_raw, c_cn, c_other])
    assert grouped2[0].album_id == "1090172"
    assert grouped2[0].page_match is not None and grouped2[0].page_match.verified is True
    assert [a.album_id for a in grouped2[0].alt_versions] == ["1017578"]


def test_manual_verify_album_endpoint_and_history_update(tmp_path: Path):
    raw_page = _make_rich_comic_page(seed=123)
    noise_page = _make_rich_comic_page(seed=555)
    crop = raw_page.crop((32, 32, 348, 488))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    crop_bytes = buf.getvalue()

    class VerifyJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            return [
                {"album_id": "422866", "title": "[テスト作者] 夜桜の契約", "author": "テスト作者", "category": "同人", "tags": ["漢化"]},
            ]

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return {
                "album_id": album_id,
                "title": "[テスト作者] 夜桜の契約",
                "author": "テスト作者",
                "authors": ["テスト作者"],
                "category": "同人",
                "tags": ["漢化"],
                "page_count": 2,
            }

        async def get_album_chapters(self, album_id: str, cfg: AppConfig):
            return [{"photo_id": album_id, "sort": "1", "title": "Main", "page_count": 2}]

        async def get_photo_images(self, photo_id: str, cfg: AppConfig):
            return [{"page": 0}, {"page": 1}]

        async def fetch_page_image(self, image_detail, cfg: AppConfig):
            return noise_page if image_detail["page"] == 0 else raw_page

        async def get_cover_path(self, album_id: str, cfg: AppConfig) -> Path:
            raise FileNotFoundError("no cover in mock")

        async def test_connection(self, cfg: AppConfig):
            return {"ok": True, "latency_ms": 5, "domain": "mock.jm", "message": "ok"}

    async def fake_runner(image_bytes: bytes, cfg: AppConfig, enabled_engines=None, on_engine_done=None):
        res = EngineResult(
            engine="saucenao",
            status="ok",
            hits=[UpstreamHit(engine="saucenao", title="[テスト作者] 夜桜の契約", author="テスト作者", similarity=92.0)],
        )
        if on_engine_done:
            await on_engine_done(res)
        return [res]

    thumbs_dir = tmp_path / "thumbs"
    cfg_mgr = ConfigManager(config_path=tmp_path / "config.json")
    storage = StorageManager(db_path=tmp_path / "jm_lens.db", thumbs_dir=thumbs_dir)
    app = create_app(
        config_manager=cfg_mgr,
        storage=storage,
        jm_client=VerifyJmClient(),  # type: ignore[arg-type]
        thumbs_dir=thumbs_dir,
        web_dir=Path(__file__).resolve().parent.parent / "web",
        upstream_runner=fake_runner,
    )
    client = TestClient(app)

    start = client.post("/api/search", files={"file": ("panel.png", crop_bytes, "image/png")}, data={"auto_trim": "false"})
    assert start.status_code == 200
    job_id = start.json()["job_id"]
    sse = client.get(f"/api/search/stream/{job_id}")
    assert "event: complete" in sse.text

    verify_r = client.post("/api/jm/verify-album", json={"album_id": "422866", "job_id": job_id, "full_scan": True})
    assert verify_r.status_code == 200
    pm = verify_r.json()["page_match"]
    assert pm["verified"] is True
    assert pm["method"] == "visual"
    assert pm["page_index"] == 2
    assert pm["match_thumb_url"].startswith("/api/thumb/match_")

    # Match thumbnail is safely readable
    thumb_r = client.get(pm["match_thumb_url"])
    assert thumb_r.status_code == 200

    # Stored history updated with confirmed page match AND deleted history cleans up match_*.jpg
    hist = client.get(f"/api/history/{job_id}").json()
    top = hist["payload"]["jm_candidates"][0]
    assert top["page_match"]["verified"] is True
    assert top["score"] == 100.0
    match_fname = pm["match_thumb_url"].removeprefix("/api/thumb/")
    assert (thumbs_dir / match_fname).is_file()
    assert client.delete(f"/api/history/{job_id}").status_code == 200
    assert not (thumbs_dir / match_fname).exists()


def test_wave3_batch_verify_reorders_verified_candidate_to_top(tmp_path: Path):
    import asyncio
    from app.jm.page_verifier import verify_candidates_pages

    target_page = _make_rich_comic_page(seed=202)
    wrong_page = _make_rich_comic_page(seed=303)
    crop = target_page.crop((32, 32, 348, 488))

    class BatchJmClient:
        async def get_album_chapters(self, album_id: str, cfg: AppConfig):
            return [{"photo_id": album_id, "sort": "1", "title": "Main"}]

        async def get_photo_images(self, photo_id: str, cfg: AppConfig):
            return [{"aid": photo_id, "p": 0}, {"aid": photo_id, "p": 1}]

        async def fetch_page_image(self, image_detail, cfg: AppConfig):
            if image_detail["aid"] == "222222" and image_detail["p"] == 1:
                return target_page
            return wrong_page

    c1 = JmCandidate(album_id="111111", title="错误的最高分本子", score=88.0)
    c2 = JmCandidate(album_id="222222", title="真正命中的本子", score=74.0)
    cfg = AppConfig(page_verify_top_n=4, page_verify_budget_sec=30)

    ranked = asyncio.run(
        verify_candidates_pages(
            candidates=[c1, c2],
            query_img=crop,
            query_ocr_lines=[],
            jm_client=BatchJmClient(),  # type: ignore[arg-type]
            cfg=cfg,
            thumbs_dir=tmp_path / "thumbs",
            job_id="wave3test",
        )
    )
    assert ranked[0].album_id == "222222"
    assert ranked[0].page_match is not None
    assert ranked[0].page_match.verified is True
    assert ranked[0].page_match.page_index == 2
    assert ranked[0].match_reasons[0].startswith("内页实锤")


def test_rootsift_matches_horizontally_mirrored_panel_and_rejects_unrelated():
    raw_page = _make_rich_comic_page(seed=77)
    other_page = _make_rich_comic_page(seed=888)
    crop = raw_page.crop((32, 32, 348, 488))
    mirrored = ImageOps.mirror(crop)

    qfeat = prepare_query_features(mirrored)
    assert qfeat.flipped_descriptors is not None
    ok_hit, inliers_hit, conf_hit = match_query_to_page(qfeat, raw_page)
    ok_neg, inliers_neg, _ = match_query_to_page(qfeat, other_page)

    assert ok_hit is True
    assert inliers_hit >= 18
    assert conf_hit >= 80.0
    assert ok_neg is False
    assert inliers_neg < 18


def test_verify_candidates_soft_budget_protects_second_candidate(tmp_path: Path):
    import asyncio
    import time as time_mod
    from app.jm.page_verifier import verify_candidates_pages

    target_page = _make_rich_comic_page(seed=512)
    wrong_page = _make_rich_comic_page(seed=613)
    crop = target_page.crop((32, 32, 348, 488))

    class SlowFirstJmClient:
        async def get_album_chapters(self, album_id: str, cfg: AppConfig):
            return [{"photo_id": album_id, "sort": "1", "title": "Main"}]

        async def get_photo_images(self, photo_id: str, cfg: AppConfig):
            if photo_id == "111111":
                return [{"aid": photo_id, "p": i} for i in range(40)]
            return [{"aid": photo_id, "p": 0}, {"aid": photo_id, "p": 1}]

        async def fetch_page_image(self, image_detail, cfg: AppConfig):
            if image_detail["aid"] == "111111":
                await asyncio.sleep(0.45)
                return wrong_page
            if image_detail["p"] == 1:
                return target_page
            return wrong_page

    c1 = JmCandidate(album_id="111111", title="慢速超大合集", score=89.0)
    c2 = JmCandidate(album_id="222222", title="排第二的真本子", score=78.0)
    cfg = AppConfig(page_verify_top_n=2, page_verify_budget_sec=15)

    t0 = time_mod.monotonic()
    ranked = asyncio.run(
        verify_candidates_pages(
            candidates=[c1, c2],
            query_img=crop,
            query_ocr_lines=[],
            jm_client=SlowFirstJmClient(),  # type: ignore[arg-type]
            cfg=cfg,
            thumbs_dir=tmp_path / "thumbs",
            job_id="softbudget",
        )
    )
    elapsed = time_mod.monotonic() - t0
    assert ranked[0].album_id == "222222"
    assert ranked[0].page_match is not None and ranked[0].page_match.verified is True
    assert elapsed < 13.0
