"""Integration tests for FastAPI endpoints, SSE stream, SQLite history, and favorites."""

import asyncio
import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import AppConfig, ConfigManager
from app.engines.models import EngineResult, UpstreamHit
from app.server import create_app
from app.storage import StorageManager


def _make_sample_png_bytes(with_borders: bool = False) -> bytes:
    img = Image.new("RGB", (240, 320), (0, 0, 0) if with_borders else (90, 120, 180))
    draw = ImageDraw.Draw(img)
    if with_borders:
        draw.rectangle([30, 40, 210, 280], fill=(230, 120, 90))
        draw.line([(30, 40), (210, 280)], fill=(20, 20, 20), width=4)
    else:
        draw.rectangle([10, 10, 230, 310], outline=(240, 240, 240), width=5)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class StubJmClient:
    async def search(self, query: str, cfg: AppConfig, page: int = 1):
        return [
            {
                "album_id": "422866",
                "title": "[テスト作者] 夜桜の契約",
                "author": "テスト作者",
                "category": "同人",
                "tags": ["全彩", "漢化"],
            }
        ]

    async def get_album_detail(self, album_id: str, cfg: AppConfig):
        return {
            "album_id": album_id,
            "title": "[テスト作者] 夜桜の契約",
            "author": "テスト作者",
            "authors": ["テスト作者"],
            "category": "同人",
            "tags": ["全彩", "漢化"],
            "page_count": 28,
        }

    async def get_cover_path(self, album_id: str, cfg: AppConfig) -> Path:
        raise FileNotFoundError("no network in test")

    async def test_connection(self, cfg: AppConfig):
        return {"ok": True, "latency_ms": 12, "domain": "mock.jm", "message": "ok"}


def _make_test_client(tmp_path: Path) -> tuple[TestClient, Path]:
    thumbs_dir = tmp_path / "thumbs"
    cfg_mgr = ConfigManager(config_path=tmp_path / "config.json")
    storage = StorageManager(db_path=tmp_path / "jm_lens.db", thumbs_dir=thumbs_dir)

    async def fake_upstream_runner(image_bytes: bytes, cfg: AppConfig, enabled_engines=None, on_engine_done=None):
        res1 = EngineResult(
            engine="saucenao",
            status="ok",
            elapsed_ms=120,
            hits=[
                UpstreamHit(
                    engine="saucenao",
                    title="[テスト作者] 夜桜の契約 [中国翻訳]",
                    author="テスト作者",
                    similarity=94.2,
                    url="https://e-hentai.org/g/12345/abcdef/",
                    source_site="E-Hentai",
                )
            ],
        )
        res2 = EngineResult(engine="ehentai", status="empty", elapsed_ms=80, hits=[])
        if on_engine_done:
            await on_engine_done(res1)
            await on_engine_done(res2)
        return [res1, res2]

    app = create_app(
        config_manager=cfg_mgr,
        storage=storage,
        jm_client=StubJmClient(),  # type: ignore[arg-type]
        thumbs_dir=thumbs_dir,
        web_dir=Path(__file__).resolve().parent.parent / "web",
        upstream_runner=fake_upstream_runner,
    )
    return TestClient(app), thumbs_dir


def test_health_and_config_roundtrip(tmp_path: Path):
    client, _ = _make_test_client(tmp_path)
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    put_r = client.put(
        "/api/config",
        json={
            "proxy_mode": "custom",
            "custom_proxy": "127.0.0.1:7890",
            "copy_format": "jm_prefix",
            "saucenao_api_key": "secret123",
        },
    )
    assert put_r.status_code == 200
    cfg = put_r.json()
    assert cfg["effective_proxy"] == "http://127.0.0.1:7890"
    assert cfg["copy_format"] == "jm_prefix"
    assert client.get("/api/config").json()["saucenao_api_key"] == "secret123"


def test_preview_preprocess_and_search_stream_history(tmp_path: Path):
    client, thumbs_dir = _make_test_client(tmp_path)
    bordered = _make_sample_png_bytes(with_borders=True)

    pre = client.post(
        "/api/preview-preprocess",
        files={"file": ("shot.png", bordered, "image/png")},
        data={"auto_trim": "true"},
    )
    assert pre.status_code == 200
    assert pre.json()["crop"]["trimmed"] is True

    start = client.post(
        "/api/search",
        files={"file": ("shot.png", bordered, "image/png")},
        data={"auto_trim": "true", "source_label": "测试截图"},
    )
    assert start.status_code == 200
    job_id = start.json()["job_id"]
    assert (thumbs_dir / f"query_{job_id}.jpg").is_file()

    # Stream SSE events to completion
    stream_resp = client.get(f"/api/search/stream/{job_id}")
    assert stream_resp.status_code == 200
    text = stream_resp.text
    assert "event: engine_done" in text
    assert "event: clues_ready" in text
    assert "event: jm_done" in text
    assert "event: complete" in text
    assert "422866" in text

    # History persisted automatically
    hist_list = client.get("/api/history").json()["items"]
    assert len(hist_list) == 1
    assert hist_list[0]["id"] == job_id
    assert hist_list[0]["top_jm_id"] == "422866"

    detail = client.get(f"/api/history/{job_id}")
    assert detail.status_code == 200
    assert detail.json()["payload"]["jm_candidates"][0]["album_id"] == "422866"

    # Delete history cleans up query thumbnail
    del_r = client.delete(f"/api/history/{job_id}")
    assert del_r.status_code == 200
    assert not (thumbs_dir / f"query_{job_id}.jpg").exists()


def test_favorites_manual_search_and_security_guards(tmp_path: Path):
    client, _ = _make_test_client(tmp_path)

    fav = client.post(
        "/api/favorites",
        json={
            "album_id": "422866",
            "title": "[テスト作者] 夜桜の契約",
            "author": "テスト作者",
            "tags": ["全彩"],
        },
    )
    assert fav.status_code == 200
    assert len(client.get("/api/favorites").json()["items"]) == 1

    manual = client.post("/api/jm/search", json={"query": "夜桜の契約", "page": 1})
    assert manual.status_code == 200
    assert manual.json()["candidates"][0]["is_favorite"] is True

    assert client.delete("/api/favorites/422866").status_code == 200
    assert len(client.get("/api/favorites").json()["items"]) == 0

    # SSRF & path traversal checks
    ssrf = client.get("/api/proxy/image", params={"url": "http://127.0.0.1:9999/test.png"})
    assert ssrf.status_code == 400
    trav = client.get("/api/thumb/..%2Fconfig.json")
    assert trav.status_code in (400, 404)


def test_iqdb_and_ascii2d_removed_from_active_engines_and_legacy_config_compat(tmp_path: Path):
    from app.config import DEFAULT_ENGINES
    from app.engines.orchestrator import (
        ENGINE_HANDLERS,
        ENGINE_ORDER,
        WAVE1_ENGINES,
        run_upstream_engines,
    )

    for removed in ("iqdb", "ascii2d"):
        assert removed not in DEFAULT_ENGINES
        assert removed not in ENGINE_ORDER
        assert removed not in WAVE1_ENGINES
        assert removed not in ENGINE_HANDLERS

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "engines": {"yandex": True, "iqdb": True, "ascii2d": True},
                "ascii2d_bovw": True,
            }
        ),
        encoding="utf-8",
    )
    cfg = ConfigManager(config_path=cfg_path).load()
    assert "iqdb" not in cfg.engines
    assert "ascii2d" not in cfg.engines
    assert cfg.engines["yandex"] is True

    res_default = asyncio.run(
        run_upstream_engines(b"img", AppConfig(), enabled_engines={"iqdb": True, "ascii2d": True})
    )
    assert [r.engine for r in res_default] == list(ENGINE_ORDER)
    assert all(r.status == "skipped" for r in res_default)
    assert "iqdb" not in {r.engine for r in res_default}
    assert "ascii2d" not in {r.engine for r in res_default}

    res_subset = asyncio.run(
        run_upstream_engines(
            b"img",
            AppConfig(),
            enabled_engines={"iqdb": True, "ascii2d": True},
            engine_subset=("iqdb", "ascii2d"),
        )
    )
    assert res_subset == []
