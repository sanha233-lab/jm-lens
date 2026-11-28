"""Unit tests for local WD14 ONNX tagger, AnimeTrace parser, and model API endpoints."""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

from app.config import AppConfig, ConfigManager
from app.engines.animetrace import parse_animetrace_response, search_animetrace
from app.engines.wd_tagger import (
    _pick_cjk_name_from_wiki,
    get_wd14_status,
    parse_danbooru_character_tag,
    preprocess_wd14_image,
    search_wd14,
)
from app.jm.clue_extractor import extract_clues_from_hits
from app.server import create_app
from app.storage import StorageManager


def test_wd14_preprocess_white_pad_bgr_nhwc_range():
    # Pure red non-square image -> padded white, BGR channel 2 should be 255 in center red box, 0 in B/G
    img = Image.new("RGB", (200, 100), (255, 0, 0))
    arr = preprocess_wd14_image(img)
    assert arr.shape == (1, 448, 448, 3)
    assert arr.dtype == np.float32
    # Top padding row should be white (255, 255, 255)
    assert float(arr[0, 5, 224, 0]) > 250.0
    assert float(arr[0, 5, 224, 2]) > 250.0
    # Center pixel is pure red in BGR => [0, 0, 255]
    center = arr[0, 224, 224]
    assert center[0] < 5.0 and center[1] < 5.0 and center[2] > 250.0


def test_wd14_skips_gracefully_when_model_uninstalled(tmp_path: Path, monkeypatch):
    import app.engines.wd_tagger as wt

    monkeypatch.setattr(wt, "get_wd14_dir", lambda: tmp_path / "missing_wd14")
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (100, 100, 100)).save(buf, format="PNG")
    import asyncio

    res = asyncio.run(search_wd14(buf.getvalue(), AppConfig()))
    assert res.engine == "wd14"
    assert res.status == "skipped"
    assert "下载" in res.hint


def test_danbooru_character_mapping_and_wiki_other_names():
    char_name, series_jp, series_cn = parse_danbooru_character_tag("inazuma_(kancolle)")
    assert char_name == "電"
    assert series_jp == "艦これ"
    assert series_cn == "舰队收藏"

    picked = _pick_cjk_name_from_wiki(["電(艦隊これくしょん)", "電(艦これ)", "電", "いなづま"])
    assert picked == "電"

    picked_full = _pick_cjk_name_from_wiki(["桜", "間桐桜", "まとうさくら"])
    assert picked_full == "間桐桜"


def test_animetrace_parser_filters_not_confident_and_preserves_confident():
    payload = {
        "code": 0,
        "data": [
            {
                "not_confident": False,
                "character": [
                    {"work": "艦隊これくしょん", "character": "電"},
                    {"work": "艦隊これくしょん", "character": "雷"},
                    {"work": "艦隊これくしょん", "character": "暁"},
                ],
            },
            {
                "not_confident": True,
                "character": [
                    {"work": "告白……", "character": "春日結愛"},
                    {"work": "IDOLY PRIDE", "character": "川咲さくら"},
                ],
            },
        ],
    }
    hits = parse_animetrace_response(payload)
    assert len(hits) == 3  # 2 confident + 1 low-confidence reference
    assert hits[0].similarity == 84.0
    assert hits[-1].similarity == 48.0
    assert hits[-1].extra["not_confident"] is True

    # Verify clue extractor includes confident char hits and drops low-confidence noise
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=6)
    queries_text = [c.query for c in all_c]
    assert any("電" in q for q in queries_text)
    assert not any("告白" in q for q in queries_text)


def test_wd14_status_endpoint_available(tmp_path: Path, monkeypatch):
    import app.engines.wd_tagger as wt

    monkeypatch.setattr(wt, "get_wd14_dir", lambda: tmp_path / "wd_model_dir")
    assert get_wd14_status()["installed"] is False

    app = create_app(
        config_manager=ConfigManager(config_path=tmp_path / "cfg.json"),
        storage=StorageManager(db_path=tmp_path / "db.db", thumbs_dir=tmp_path / "thumbs"),
        thumbs_dir=tmp_path / "thumbs",
        web_dir=Path(__file__).resolve().parent.parent / "web",
    )
    client = TestClient(app)
    r = client.get("/api/models/wd14/status")
    assert r.status_code == 200
    body = r.json()
    assert body["installed"] is False
    assert body["model_id"] == "wd-vit-tagger-v3"


def test_wd14_download_atomic_lock_prevents_concurrent_race(tmp_path: Path, monkeypatch):
    import asyncio
    import time as time_mod
    import app.engines.wd_tagger as wt

    monkeypatch.setattr(wt, "get_wd14_dir", lambda: tmp_path / "wd_dl_lock")
    with wt._DL_LOCK:
        wt._DL_STATE.update({"downloading": False, "progress_pct": 0.0, "downloaded_mb": 0.0, "total_mb": 0.0, "error": ""})

    calls = 0

    def fake_run_dl(cfg):
        nonlocal calls
        calls += 1
        time_mod.sleep(0.15)
        with wt._DL_LOCK:
            wt._DL_STATE["downloading"] = False
        return wt.get_wd14_status()

    monkeypatch.setattr(wt, "_run_download_locked", fake_run_dl)

    async def _run():
        s1 = wt.start_wd14_download(AppConfig())
        s2 = wt.start_wd14_download(AppConfig())
        assert s1["downloading"] is True
        assert s2["downloading"] is True
        await asyncio.sleep(0.25)

    asyncio.run(_run())
    assert calls == 1


def test_alt_version_preserves_metadata_and_strips_traditional_suffixes():
    from app.engines.models import JmCandidate, PageMatchInfo
    from app.jm.matcher import group_candidate_versions, normalize_work_group_key

    assert normalize_work_group_key("作品标题 [AI漢化] 第1話") == normalize_work_group_key("作品標題 [ai汉化] 第1话")
    c_cn = JmCandidate(
        album_id="101",
        title="[作者] 同一作品 [中國翻譯]",
        author="作者",
        tags=["漢化", "巨乳"],
        match_reasons=["核心书名高度匹配"],
        score=86.0,
    )
    c_raw = JmCandidate(
        album_id="102",
        title="[作者] 同一作品 [DL版]",
        author="作者",
        tags=["生肉"],
        score=85.0,
    )
    grouped = group_candidate_versions([c_cn, c_raw])
    assert grouped[0].album_id == "101"
    grouped[0].alt_versions[0].page_match = PageMatchInfo(verified=True, method="visual", page_index=5, confidence=95.0)
    grouped[0].alt_versions[0].score = 100.0
    regrouped = group_candidate_versions(grouped)
    assert regrouped[0].album_id == "102"
    assert regrouped[0].alt_versions[0].album_id == "101"
    assert regrouped[0].alt_versions[0].tags == ["漢化", "巨乳"]
    assert regrouped[0].alt_versions[0].match_reasons == ["核心书名高度匹配"]
