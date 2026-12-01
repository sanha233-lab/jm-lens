"""Priority rules that keep the one correct clue alive among crowd-noise clues."""

from app.engines.models import UpstreamHit
from app.jm.clue_extractor import extract_clues_from_hits


def test_social_media_attribution_prefix_not_emitted_as_title():
    """A 'user on X:' attribution prefix and an RT marker are page furniture, not titles."""
    hits = [
        UpstreamHit(
            engine="google_lens",
            title='武器 on X: "RT @mega_muska: でもんじゃ はじまるんじゃ',
            similarity=88.0,
        )
    ]
    _, all_clues = extract_clues_from_hits(hits, max_auto_queries=6)
    titles = [c.query for c in all_clues if c.kind == "title"]

    assert "武器 on" not in titles
    assert not any(q.startswith("RT @") for q in titles)
    assert titles[0] == "でもんじゃ はじまるんじゃ"



def test_navigation_fragment_not_emitted_as_title():
    """Pagination and site-chrome fragments are not work titles."""
    hits = [
        UpstreamHit(engine="google_lens", title="Page 875 of 2733", similarity=88.0),
        UpstreamHit(engine="google_lens", title="画像検索", similarity=78.0),
        UpstreamHit(engine="google_lens", title="コミックDAYS", similarity=78.0),
    ]
    _, all_clues = extract_clues_from_hits(hits, max_auto_queries=6)
    titles = [c.query.strip() for c in all_clues if c.kind == "title"]

    assert "Page 875 of 2733" not in titles
    assert "画像検索" not in titles
    assert "コミックDAYS" not in titles


def test_bing_noise_filter_blocks_serp_chrome_and_domains():
    from app.engines.bing import _is_bing_noise

    for title in ("視覚探索", "VisualSearch", "Visual Studio Code", "探し物を見つける", "作品検索"):
        assert _is_bing_noise(title, "https://example.com/page") is True

    for domain in ("visualstudio.com", "www.psytoolkit.org", "en.wikipedia.org", "assets.clip-studio.com"):
        assert _is_bing_noise("Some Page Title", f"https://{domain}/foo") is True

    assert _is_bing_noise("しまい×きょーだい", "https://e-hentai.org/g/12345/abc/") is False


def test_google_lens_retries_once_on_empty_or_transient_error_but_never_on_captcha(monkeypatch):
    import asyncio
    import app.engines.google_lens as gl_mod
    from app.config import AppConfig
    from app.engines.google_lens import search_google_lens

    monkeypatch.setattr(gl_mod, "find_system_browser", lambda exe="": "C:/Program Files/Edge/msedge.exe")

    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(gl_mod.asyncio, "sleep", fast_sleep)

    # 1. Empty on attempt 1 -> retries once and succeeds on attempt 2
    calls: list[int] = []

    async def fake_run_empty_then_ok(cfg, fn):
        calls.append(1)
        if len(calls) == 1:
            return "https://lens.google.com/1", []
        return "https://lens.google.com/2", [{"href": "https://e-hentai.org/g/1/a/", "text": "姉活マッチング", "site": "E-Hentai", "thumb": ""}]

    monkeypatch.setattr(gl_mod, "run_with_browser", fake_run_empty_then_ok)
    res_empty_retry = asyncio.run(search_google_lens(b"fake-img", AppConfig()))
    assert len(calls) == 2
    assert res_empty_retry.status == "ok"
    assert res_empty_retry.hits[0].title == "姉活マッチング"

    # 2. Transient error on attempt 1 -> retries once and succeeds on attempt 2
    calls.clear()

    async def fake_run_err_then_ok(cfg, fn):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("transient timeout")
        return "https://lens.google.com/3", [{"href": "https://e-hentai.org/g/2/b/", "text": "あねぬま。", "site": "E-Hentai", "thumb": ""}]

    monkeypatch.setattr(gl_mod, "run_with_browser", fake_run_err_then_ok)
    res_err_retry = asyncio.run(search_google_lens(b"fake-img", AppConfig()))
    assert len(calls) == 2
    assert res_err_retry.status == "ok"
    assert res_err_retry.hits[0].title == "あねぬま。"

    # 3. Captcha block -> NEVER retries (1 call only)
    calls.clear()

    async def fake_run_captcha(cfg, fn):
        calls.append(1)
        raise RuntimeError("GOOGLE_CAPTCHA_BLOCKED")

    monkeypatch.setattr(gl_mod, "run_with_browser", fake_run_captcha)
    res_captcha = asyncio.run(search_google_lens(b"fake-img", AppConfig()))
    assert len(calls) == 1
    assert res_captcha.status == "error"
    assert "人机验证" in res_captcha.error_message

    # 4. allow_retry=False -> 1 call only on empty result
    calls.clear()

    async def fake_run_empty(cfg, fn):
        calls.append(1)
        return "https://lens.google.com/4", []

    monkeypatch.setattr(gl_mod, "run_with_browser", fake_run_empty)
    res_no_retry = asyncio.run(search_google_lens(b"fake-img", AppConfig(), allow_retry=False))
    assert len(calls) == 1
    assert res_no_retry.status == "empty"
