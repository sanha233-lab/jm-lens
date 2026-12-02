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


def test_deep_expansion_runs_textless_retry_when_w1_weak(monkeypatch):
    import app.engines.orchestrator as orch_mod

    # Height 200 (< 240) skips watermark corner trim while >= 120 supports text erasure
    img = Image.new("RGB", (320, 200), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 20, 120, 50], fill=(20, 20, 20))

    lens_calls: list[tuple[bytes, bool]] = []
    eh_calls: list[bytes] = []

    async def fake_lens(image_bytes: bytes, cfg: AppConfig, *, allow_retry: bool = True) -> EngineResult:
        lens_calls.append((image_bytes, allow_retry))
        if len(lens_calls) == 1:
            return EngineResult(engine="google_lens", status="empty", hits=[])
        return EngineResult(
            engine="google_lens",
            status="ok",
            hits=[UpstreamHit(engine="google_lens", title="Textless Lens Hit", similarity=88.0)],
        )

    async def fake_eh(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
        eh_calls.append(image_bytes)
        return EngineResult(
            engine="ehentai",
            status="ok",
            hits=[UpstreamHit(engine="ehentai", title="[Author] Raw Title", author="Author", similarity=92.0, source_site="E-Hentai")],
        )

    async def fake_noop(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
        return EngineResult(engine="saucenao", status="empty", hits=[])

    monkeypatch.setattr(orch_mod, "search_google_lens", fake_lens)
    monkeypatch.setitem(orch_mod.ENGINE_HANDLERS, "ehentai", fake_eh)
    monkeypatch.setitem(orch_mod.ENGINE_HANDLERS, "saucenao", fake_noop)
    monkeypatch.setattr(orch_mod, "generate_panel_subcrops", lambda *_args, **_kwargs: [])

    enabled = {"google_lens": True, "ehentai": True, "saucenao": True, "yandex": False, "bing": False, "baidu": False}
    boxes = [(0.125, 0.1, 0.375, 0.25)]

    out_weak = asyncio.run(
        orch_mod.run_deep_expansion(img, AppConfig(), enabled, text_boxes=boxes, has_strong_w1=False)
    )
    assert len(lens_calls) == 2
    assert len(eh_calls) == 1
    eh_res = next(r for r in out_weak if r.engine == "ehentai")
    assert eh_res.hits[0].extra.get("textless") is True
    assert "抹字重搜" in eh_res.hits[0].source_site

    lens_calls.clear()
    eh_calls.clear()
    asyncio.run(
        orch_mod.run_deep_expansion(img, AppConfig(), enabled, text_boxes=boxes, has_strong_w1=True)
    )
    assert len(lens_calls) == 1
    assert len(eh_calls) == 0


def test_search_accepts_optional_hint_author(tmp_path: Path):
    client, _ = _make_test_client(tmp_path)
    img_bytes = _make_sample_png_bytes(with_borders=False)
    start = client.post(
        "/api/search",
        files={"file": ("niche.png", img_bytes, "image/png")},
        data={"auto_trim": "false", "hint_author": "追加作者X"},
    )
    assert start.status_code == 200
    job_id = start.json()["job_id"]
    stream_resp = client.get(f"/api/search/stream/{job_id}")
    assert stream_resp.status_code == 200
    assert "event: clues_ready" in stream_resp.text
    assert "追加作者X" in stream_resp.text
    assert "指定画师/社团" in stream_resp.text
    assert "event: complete" in stream_resp.text
    assert "422866" in stream_resp.text


def test_format_ehentai_cookie_header():
    from app.engines.ehentai import format_ehentai_cookie_header

    header_ex, has_ex = format_ehentai_cookie_header(
        [
            {"name": "igneous", "value": "mystery", "domain": ".e-hentai.org"},
            {"name": "ipb_member_id", "value": "12345", "domain": ".e-hentai.org"},
            {"name": "ipb_pass_hash", "value": "abcdef", "domain": ".e-hentai.org"},
            {"name": "igneous", "value": "real_ex_val", "domain": ".exhentai.org"},
        ]
    )
    assert header_ex == "ipb_member_id=12345; ipb_pass_hash=abcdef; igneous=real_ex_val"
    assert has_ex is True

    header_mystery, has_ex_mystery = format_ehentai_cookie_header(
        [
            {"name": "ipb_member_id", "value": "12345", "domain": ".e-hentai.org"},
            {"name": "ipb_pass_hash", "value": "abcdef", "domain": ".e-hentai.org"},
            {"name": "igneous", "value": "mystery", "domain": ".exhentai.org"},
        ]
    )
    assert header_mystery == "ipb_member_id=12345; ipb_pass_hash=abcdef; igneous=mystery"
    assert has_ex_mystery is False

    missing, has_missing = format_ehentai_cookie_header(
        [{"name": "ipb_member_id", "value": "12345", "domain": ".e-hentai.org"}]
    )
    assert missing == ""
    assert has_missing is False


def test_put_config_persists_vlm_fallback_and_system_prompt(tmp_path: Path):
    client, _ = _make_test_client(tmp_path)
    put_r = client.put(
        "/api/config",
        json={
            "vlm_fallback_model": "deepseek-v4-pro",
            "vlm_system_prompt": "Custom cataloging prompt",
        },
    )
    assert put_r.status_code == 200
    body = put_r.json()
    assert body["vlm_fallback_model"] == "deepseek-v4-pro"
    assert body["vlm_system_prompt"] == "Custom cataloging prompt"
    loaded = client.get("/api/config").json()
    assert loaded["vlm_fallback_model"] == "deepseek-v4-pro"
    assert loaded["vlm_system_prompt"] == "Custom cataloging prompt"


def test_search_ehentai_sends_fs_exp_only_when_exhentai_enabled(monkeypatch):
    import app.engines.ehentai as eh_mod

    recorded_parts: list[list[tuple[str, bytes]]] = []
    recorded_urls: list[str] = []

    class _FakeCurlMime:
        def __init__(self):
            self.parts: list[tuple[str, bytes]] = []

        def addpart(self, *, name: str, data: bytes, **_kwargs):
            self.parts.append((name, data))

        def close(self):
            return None

    class _FakeResp:
        status_code = 200
        text = "<html><div class='itg'></div><p>No unfiltered results</p></html>"
        url = "https://exhentai.org/"

    class _FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, *, multipart: _FakeCurlMime, **_kwargs):
            recorded_urls.append(url)
            recorded_parts.append(list(multipart.parts))
            return _FakeResp()

    monkeypatch.setattr(eh_mod, "CurlMime", _FakeCurlMime)
    monkeypatch.setattr(eh_mod, "AsyncSession", _FakeSession)

    cfg_ex = AppConfig(use_exhentai=True, ehentai_cookies="ipb_member_id=1; ipb_pass_hash=2; igneous=3")
    asyncio.run(eh_mod.search_ehentai(b"img", cfg_ex))
    assert recorded_urls[-1] == "https://upld.exhentai.org/upld/image_lookup.php"
    ex_names = {n: d for n, d in recorded_parts[-1]}
    assert ex_names["f_sfile"] == b"File Search"
    assert ex_names["fs_similar"] == b"on"
    assert ex_names["fs_exp"] == b"on"

    cfg_pub = AppConfig(use_exhentai=False, ehentai_cookies="")
    asyncio.run(eh_mod.search_ehentai(b"img", cfg_pub))
    assert recorded_urls[-1] == "https://upld.e-hentai.org/image_lookup.php"
    pub_names = {n: d for n, d in recorded_parts[-1]}
    assert pub_names["f_sfile"] == b"File Search"
    assert "fs_exp" not in pub_names


def test_exhentai_login_cookies_endpoint_persists_and_handles_failure(tmp_path: Path, monkeypatch):
    import app.server as server_mod

    client, _ = _make_test_client(tmp_path)

    async def fake_capture_ok(cfg: AppConfig, timeout_sec: int = 180) -> dict:
        return {
            "ok": True,
            "has_exhentai": True,
            "cookies": "ipb_member_id=111; ipb_pass_hash=222; igneous=333",
            "cookie_names": ["ipb_member_id", "ipb_pass_hash", "igneous"],
            "message": "已成功获取 ExHentai (里站) Cookie 并自动启用里站识图",
        }

    monkeypatch.setattr(server_mod, "capture_exhentai_cookies_via_browser", fake_capture_ok)
    resp_ok = client.post("/api/ehentai/login-cookies")
    assert resp_ok.status_code == 200
    data_ok = resp_ok.json()
    assert data_ok["ok"] is True
    assert data_ok["has_exhentai"] is True
    assert data_ok["config"]["use_exhentai"] is True
    assert data_ok["config"]["ehentai_cookies"] == "ipb_member_id=111; ipb_pass_hash=222; igneous=333"
    saved = client.get("/api/config").json()
    assert saved["use_exhentai"] is True
    assert saved["ehentai_cookies"] == "ipb_member_id=111; ipb_pass_hash=222; igneous=333"

    async def fake_capture_fail(cfg: AppConfig, timeout_sec: int = 180) -> dict:
        return {
            "ok": False,
            "has_exhentai": False,
            "cookies": "",
            "cookie_names": [],
            "message": "等待登录超时或浏览器已关闭，未获取到 Cookie",
        }

    monkeypatch.setattr(server_mod, "capture_exhentai_cookies_via_browser", fake_capture_fail)
    resp_fail = client.post("/api/ehentai/login-cookies")
    assert resp_fail.status_code == 200
    data_fail = resp_fail.json()
    assert data_fail["ok"] is False
    assert "未获取到 Cookie" in data_fail["message"]
    assert client.get("/api/config").json()["ehentai_cookies"] == "ipb_member_id=111; ipb_pass_hash=222; igneous=333"


def test_clean_browser_path_and_chrome_priority(tmp_path: Path):
    from app.engines.browser_helper import (
        DEFAULT_BROWSER_CANDIDATES,
        clean_browser_executable_path,
        find_system_browser,
    )

    assert DEFAULT_BROWSER_CANDIDATES[0].lower().endswith("chrome.exe")

    chrome_dir = tmp_path / "ChromeDir"
    chrome_dir.mkdir()
    fake_chrome = chrome_dir / "chrome.exe"
    fake_chrome.write_bytes(b"")

    dirty = f'\ufeff\u202a"{fake_chrome}"\u202c'
    assert clean_browser_executable_path(dirty) == str(fake_chrome)
    assert find_system_browser(dirty) == str(fake_chrome)
    assert find_system_browser(str(chrome_dir)) == str(fake_chrome)
    assert AppConfig(browser_executable=dirty).browser_executable == str(fake_chrome)


def test_capture_exhentai_cookies_rejects_missing_explicit_browser(tmp_path: Path):
    from app.engines.ehentai import capture_exhentai_cookies_via_browser

    missing_exe = str(tmp_path / "nonexistent_chrome.exe")
    res = asyncio.run(
        capture_exhentai_cookies_via_browser(AppConfig(browser_executable=missing_exe), timeout_sec=5)
    )
    assert res["ok"] is False
    assert "指定的浏览器路径不存在" in res["message"]


def test_exhentai_login_cookies_forwards_browser_override(tmp_path: Path, monkeypatch):
    import app.server as server_mod

    client, _ = _make_test_client(tmp_path)
    seen_cfgs: list[AppConfig] = []

    async def fake_capture(cfg: AppConfig, timeout_sec: int = 180) -> dict:
        seen_cfgs.append(cfg)
        return {
            "ok": False,
            "has_exhentai": False,
            "cookies": "",
            "cookie_names": [],
            "message": "mocked",
        }

    monkeypatch.setattr(server_mod, "capture_exhentai_cookies_via_browser", fake_capture)
    resp = client.post(
        "/api/ehentai/login-cookies",
        json={
            "browser_executable": "\u202a" + r'"C:\Custom\Chrome\chrome.exe"',
            "proxy_mode": "custom",
            "custom_proxy": "127.0.0.1:7897",
        },
    )
    assert resp.status_code == 200
    assert seen_cfgs[-1].browser_executable == r"C:\Custom\Chrome\chrome.exe"
    assert seen_cfgs[-1].proxy_mode == "custom"
    assert seen_cfgs[-1].resolve_proxy() == "http://127.0.0.1:7897"


def test_extract_ehentai_cookies_from_curl_tsv_and_json():
    from app.engines.common import extract_ehentai_cookies, sanitize_cookies

    curl_bash = (
        "curl 'https://exhentai.org/' "
        "-H 'accept: text/html' "
        "-b 'ipb_member_id=12345; ipb_pass_hash=deadbeef; igneous=cafe9876'"
    )
    assert extract_ehentai_cookies(curl_bash) == (
        "ipb_member_id=12345; ipb_pass_hash=deadbeef; igneous=cafe9876",
        True,
    )
    assert sanitize_cookies(curl_bash) == "ipb_member_id=12345; ipb_pass_hash=deadbeef; igneous=cafe9876"

    curl_cmd = (
        'curl ^"https://exhentai.org/^" ^\n'
        '  -H ^"cookie: ipb_member_id=555; ipb_pass_hash=666; igneous=777^"'
    )
    assert extract_ehentai_cookies(curl_cmd) == (
        "ipb_member_id=555; ipb_pass_hash=666; igneous=777",
        True,
    )

    tsv_rows = (
        "ipb_member_id\t222\t.exhentai.org\t/\tSession\n"
        "ipb_pass_hash\tabcdef\t.exhentai.org\t/\tSession\n"
        "igneous\tmystery\t.e-hentai.org\t/\tSession\n"
        "igneous\tvalid_ig\t.exhentai.org\t/\tSession"
    )
    assert extract_ehentai_cookies(tsv_rows) == (
        "ipb_member_id=222; ipb_pass_hash=abcdef; igneous=valid_ig",
        True,
    )

    json_mystery = json.dumps(
        [
            {"name": "ipb_member_id", "value": "99", "domain": ".e-hentai.org"},
            {"name": "ipb_pass_hash", "value": "hash99", "domain": ".e-hentai.org"},
            {"name": "igneous", "value": "mystery", "domain": ".exhentai.org"},
        ]
    )
    assert extract_ehentai_cookies(json_mystery) == (
        "ipb_member_id=99; ipb_pass_hash=hash99; igneous=mystery",
        False,
    )


def test_app_config_auto_normalizes_pasted_curl_cookies():
    curl_hdr = (
        "curl 'https://exhentai.org/' "
        "-H 'cookie: ipb_member_id=777; ipb_pass_hash=888; igneous=999'"
    )
    cfg = AppConfig(ehentai_cookies=curl_hdr)
    assert cfg.ehentai_cookies == "ipb_member_id=777; ipb_pass_hash=888; igneous=999"


def test_import_ehentai_cookies_endpoint_and_extension_cors(tmp_path: Path):
    client, _ = _make_test_client(tmp_path)

    ext_origin = "chrome-extension://abcdefghijklmnop"
    pre = client.options(
        "/api/ehentai/import-cookies",
        headers={"Origin": ext_origin, "Access-Control-Request-Method": "POST"},
    )
    assert pre.status_code == 204
    assert pre.headers.get("access-control-allow-origin") == ext_origin

    bad_r = client.post(
        "/api/ehentai/import-cookies",
        json={"cookies": "foo=bar"},
        headers={"Origin": ext_origin},
    )
    assert bad_r.status_code == 200
    assert bad_r.json()["ok"] is False
    assert bad_r.headers.get("access-control-allow-origin") == ext_origin

    curl_payload = "curl 'https://exhentai.org/' -H 'cookie: ipb_member_id=444; ipb_pass_hash=555; igneous=666'"
    ok_r = client.post(
        "/api/ehentai/import-cookies",
        json={"cookies": curl_payload},
        headers={"Origin": ext_origin},
    )
    assert ok_r.status_code == 200
    body = ok_r.json()
    assert body["ok"] is True
    assert body["has_exhentai"] is True
    assert set(body["cookie_names"]) == {"ipb_member_id", "ipb_pass_hash", "igneous"}
    assert ok_r.headers.get("access-control-allow-origin") == ext_origin

    saved = client.get("/api/config").json()
    assert saved["ehentai_cookies"] == "ipb_member_id=444; ipb_pass_hash=555; igneous=666"
    assert saved["use_exhentai"] is True

    third_party = client.post(
        "/api/ehentai/import-cookies",
        json={"cookies": "ipb_member_id=1; ipb_pass_hash=2"},
        headers={"Origin": "https://evil.example"},
    )
    assert third_party.headers.get("access-control-allow-origin") is None


def test_chrome_extension_manifest_is_valid_mv3():
    ext_dir = Path(__file__).resolve().parent.parent / "chrome-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert "cookies" in manifest["permissions"]
    assert (ext_dir / "popup.html").is_file()
    assert (ext_dir / "popup.js").is_file()
