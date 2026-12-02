"""Offline unit tests for VLM payload/JSON parsing and cross-site E-Hentai GData bridge."""

from __future__ import annotations

import asyncio

from app.config import AppConfig
from app.engines.vlm import (
    _build_gemini_payload,
    _build_openai_payload,
    _parse_vlm_json,
    search_vlm_visual,
)
from app.jm.metadata_bridge import parse_dlsite_product_item, parse_eh_gdata_item


def test_vlm_skips_when_api_key_empty():
    cfg = AppConfig(vlm_api_key="")
    res = asyncio.run(search_vlm_visual(b"fake-bytes", cfg))
    assert res.engine == "vlm"
    assert res.status == "skipped"


def test_vlm_json_parser_and_protocol_payloads():
    fenced = '```json\n{"title_guesses": ["魔砲少女シエスタ"], "author_guesses": ["まゃ～吾郎"], "has_ai_watermark": true}\n```'
    parsed = _parse_vlm_json(fenced)
    assert parsed["title_guesses"] == ["魔砲少女シエスタ"]
    assert parsed["has_ai_watermark"] is True

    oa = _build_openai_payload("gpt-4o-mini", "hello", "QUJD")
    assert oa["model"] == "gpt-4o-mini"
    assert oa["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    gm = _build_gemini_payload("hello", "QUJD")
    assert gm["contents"][0]["parts"][1]["inline_data"]["data"] == "QUJD"


def test_parse_eh_gdata_item_extracts_jp_title_and_artist():
    meta = {
        "gid": 1442773,
        "token": "d5dac8ab11",
        "title": "(C92) [Tekkamaki (Tetsuyama Kaya)] Tsumetai Binetsu -Kyoudai Hen-",
        "title_jpn": "(C92) [鉄華巻 (鉄山かや)] 冷たい微熱 -兄妹編-",
        "tags": ["group:tekkamaki", "artist:tetsuyama kaya", "female:imouto"],
        "thumb": "https://ehgt.org/sample.jpg",
    }
    hit = parse_eh_gdata_item(meta)
    assert hit is not None
    assert hit.engine == "ehentai"
    assert hit.title_jp == "(C92) [鉄華巻 (鉄山かや)] 冷たい微熱 -兄妹編-"
    assert hit.author == "tetsuyama kaya"
    assert hit.circle == "tekkamaki"
    assert hit.similarity == 92.0
    assert hit.url == "https://e-hentai.org/g/1442773/d5dac8ab11/"


def test_parse_dlsite_product_item_extracts_title_circle_and_illustrator():
    dl = {
        "workno": "RJ01122334",
        "work_name": "秘密の放課後",
        "maker_name": "夜桜堂",
        "creaters": {"illust": [{"name": "高嶋しょあ"}]},
        "genres": [{"name": "純愛"}, {"name": "学園"}],
    }
    hit = parse_dlsite_product_item(dl, "RJ01122334")
    assert hit is not None
    assert hit.title == "秘密の放課後"
    assert hit.title_jp == "秘密の放課後"
    assert hit.author == "高嶋しょあ"
    assert hit.circle == "夜桜堂"
    assert "RJ01122334" in hit.url
    assert hit.extra["dlsite_code"] == "RJ01122334"


def test_transliterate_latin_titles_skips_short_items_and_uses_fallback_on_refusal(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.vlm import transliterate_latin_titles

    calls: list[tuple[str, str]] = []

    async def fake_call_vlm_text(prompt: str, image_bytes: bytes | None, cfg: AppConfig) -> str:
        calls.append((cfg.vlm_model, prompt))
        if cfg.vlm_model == "fast-strict":
            return "Sorry, I cannot translate that."
        if "Cross My Heart" in prompt:
            return "クロス・マイ・ハート"
        if "Tsundere Fuuki Iin" in prompt:
            return "ツンデレ風紀委員"
        return ""

    monkeypatch.setattr(vlm_mod, "_call_vlm_text", fake_call_vlm_text)

    cfg = AppConfig(
        vlm_api_key="test-key",
        vlm_model="fast-strict",
        vlm_fallback_model="slow-permissive",
    )
    out = asyncio.run(
        transliterate_latin_titles(
            ["Shayo", "Short", "Cross My Heart ~ Tsundere Fuuki Iin"],
            cfg,
        )
    )
    assert out == ["クロスマイハート ツンデレ風紀委員"]
    assert all("Shayo" not in p for _, p in calls)
    assert any(m == "slow-permissive" for m, _ in calls)


def test_synthesize_clues_with_vlm_retries_fallback_and_marks_synthesized(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.models import UpstreamHit
    from app.engines.vlm import synthesize_clues_with_vlm

    models_called: list[str] = []

    async def fake_call_vlm_text(prompt: str, image_bytes: bytes | None, cfg: AppConfig) -> str:
        models_called.append(cfg.vlm_model)
        if cfg.vlm_model == "fast-strict":
            return "I cannot assist with adult content."
        return '{"japanese_titles": ["テスト作品"], "authors_or_circles": ["テスト作者"], "fallback_jm_tags": []}'

    monkeypatch.setattr(vlm_mod, "_call_vlm_text", fake_call_vlm_text)

    cfg = AppConfig(
        vlm_api_key="test-key",
        vlm_model="fast-strict",
        vlm_fallback_model="slow-permissive",
    )
    hits, tags = asyncio.run(
        synthesize_clues_with_vlm(
            b"fake-img",
            [UpstreamHit(engine="google_lens", title="Test Work", similarity=88.0)],
            cfg,
        )
    )
    assert models_called == ["fast-strict", "slow-permissive"]
    assert tags == []
    assert [h.title for h in hits] == ["テスト作品", "テスト作者"]
    assert all(h.extra.get("vlm_synthesized") is True for h in hits)


def test_synthesize_clues_with_vlm_respects_timeout_and_skips_overbudget_fallback(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.models import UpstreamHit
    from app.engines.vlm import synthesize_clues_with_vlm

    called: list[str] = []

    async def fake_timeout_vlm(prompt: str, image_bytes: bytes | None, cfg: AppConfig) -> str:
        called.append(cfg.vlm_model)
        raise TimeoutError("simulated timeout")

    monkeypatch.setattr(vlm_mod, "_call_vlm_text", fake_timeout_vlm)
    cfg = AppConfig(
        vlm_api_key="test-key",
        vlm_model="fast-strict",
        vlm_fallback_model="slow-permissive",
    )
    hits, tags = asyncio.run(
        synthesize_clues_with_vlm(
            b"fake-img",
            [UpstreamHit(engine="google_lens", title="Test Work", similarity=88.0)],
            cfg,
        )
    )
    assert hits == []
    assert tags == []
    assert len(called) >= 1


def test_transliterate_cyrillic_title_echo_triggers_fallback_to_japanese(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.vlm import _is_cyrillic_title, _is_foreign_title, transliterate_latin_titles

    assert _is_cyrillic_title("Фукуяма Наото Succubatic") is True
    assert _is_cyrillic_title("日本語") is False
    assert _is_foreign_title("Фукуяма Наото Succubatic") is True
    assert _is_foreign_title("Cross My Heart ~ Tsundere Fuuki Iin") is True

    calls: list[tuple[str, str]] = []

    async def fake_call_vlm_text(prompt: str, image_bytes: bytes | None, cfg: AppConfig) -> str:
        calls.append((cfg.vlm_model, prompt))
        if cfg.vlm_model == "fast-strict":
            # Echoing Cyrillic back without Japanese/Chinese must be treated as unusable.
            return "Фукуяма Наото Succubatic"
        return "復八磨直兎 サキュバティック"

    monkeypatch.setattr(vlm_mod, "_call_vlm_text", fake_call_vlm_text)

    cfg = AppConfig(
        vlm_api_key="test-key",
        vlm_model="fast-strict",
        vlm_fallback_model="slow-permissive",
    )
    out = asyncio.run(transliterate_latin_titles(["Фукуяма Наото Succubatic"], cfg))
    assert out == ["復八磨直兎 サキュバティック"]
    assert [m for m, _ in calls] == ["fast-strict", "slow-permissive"]


def test_vlm_prompts_neutralized_and_preserve_json_keys():
    from app.engines.vlm import SYNTHESIZE_PROMPT_TMPL, VISUAL_DETECTIVE_PROMPT

    assert "禁漫" not in VISUAL_DETECTIVE_PROMPT
    assert "巨乳" not in VISUAL_DETECTIVE_PROMPT
    assert "禁漫" not in SYNTHESIZE_PROMPT_TMPL
    assert "巨乳" not in SYNTHESIZE_PROMPT_TMPL
    for key in (
        "title_guesses",
        "author_guesses",
        "ip_or_fandom",
        "character_names",
        "key_dialogue_or_watermarks",
        "jm_search_queries",
        "fallback_jm_tags",
        "has_ai_watermark",
    ):
        assert f'"{key}"' in VISUAL_DETECTIVE_PROMPT
    synth_formatted = SYNTHESIZE_PROMPT_TMPL.format(hits_text="- sample")
    for key in (
        "japanese_titles",
        "traditional_chinese_titles",
        "authors_or_circles",
        "ip_or_characters",
        "fallback_jm_tags",
    ):
        assert f'"{key}"' in synth_formatted


def test_vlm_payload_builders_inject_optional_system_prompt():
    oa_empty = _build_openai_payload("gpt-4o-mini", "hello", None, system_prompt="")
    assert [m["role"] for m in oa_empty["messages"]] == ["user"]
    oa_sys = _build_openai_payload("gpt-4o-mini", "hello", None, system_prompt="SYS")
    assert [m["role"] for m in oa_sys["messages"]] == ["system", "user"]
    assert oa_sys["messages"][0]["content"] == "SYS"

    gm_empty = _build_gemini_payload("hello", None, system_prompt="")
    assert "systemInstruction" not in gm_empty
    gm_sys = _build_gemini_payload("hello", None, system_prompt="SYS")
    assert gm_sys["systemInstruction"] == {"parts": [{"text": "SYS"}]}


def test_call_vlm_text_uses_custom_or_default_system_prompt(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.vlm import DEFAULT_VLM_SYSTEM_PROMPT, _call_vlm_text

    sent_payloads: list[dict] = []

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": '{"title_guesses": ["Test"]}'}}]}

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            sent_payloads.append(kwargs["json"])
            return _FakeResponse()

    monkeypatch.setattr(vlm_mod.httpx, "AsyncClient", _FakeAsyncClient)

    cfg_default = AppConfig(vlm_provider="openai", vlm_api_key="test-key", vlm_model="m1", vlm_system_prompt="")
    res_default = asyncio.run(_call_vlm_text("ping", None, cfg_default))
    assert "Test" in res_default
    assert sent_payloads[-1]["messages"][0] == {"role": "system", "content": DEFAULT_VLM_SYSTEM_PROMPT}

    cfg_custom = AppConfig(vlm_provider="openai", vlm_api_key="test-key", vlm_model="m1", vlm_system_prompt="Custom Policy")
    asyncio.run(search_vlm_visual(b"fake-img", cfg_custom))
    assert sent_payloads[-1]["messages"][0] == {"role": "system", "content": "Custom Policy"}


def test_transliterate_single_title_keeps_completed_segment_on_partial_timeout(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.vlm import _TRANSLITERATE_SYSTEM_PROMPT, _transliterate_single_title

    seen_prompts: list[str] = []

    async def fake_translate_seg(segment: str, cfg: AppConfig) -> str:
        if "Cross My Heart" in segment:
            await asyncio.sleep(2.0)
            return "クロスマイハート"
        tr_cfg = cfg.model_copy(update={"vlm_system_prompt": _TRANSLITERATE_SYSTEM_PROMPT})
        seen_prompts.append(tr_cfg.vlm_system_prompt)
        return "ツンデレ風紀委員と金髪"

    monkeypatch.setattr(vlm_mod, "_translate_title_segment", fake_translate_seg)
    cfg = AppConfig(vlm_api_key="test-key", vlm_model="m1", vlm_system_prompt="Visual JSON Policy")
    res = asyncio.run(
        _transliterate_single_title("Cross My Heart ~ Tsundere Fuuki Iin to Kinpatsu", cfg, seg_timeout=0.05)
    )
    assert res == "ツンデレ風紀委員と金髪"
    assert seen_prompts == [_TRANSLITERATE_SYSTEM_PROMPT]


def test_translate_title_segment_uses_light_transliterate_system_prompt(monkeypatch):
    import app.engines.vlm as vlm_mod
    from app.engines.vlm import _TRANSLITERATE_SYSTEM_PROMPT, _translate_title_segment

    sent_sys: list[str] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "ツンデレ風紀委員と金髪"}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            sent_sys.append(kwargs["json"]["messages"][0]["content"])
            return _FakeResp()

    monkeypatch.setattr(vlm_mod.httpx, "AsyncClient", _FakeClient)
    cfg = AppConfig(vlm_api_key="test-key", vlm_model="m1", vlm_system_prompt="Heavy Visual JSON Policy")
    out = asyncio.run(_translate_title_segment("Tsundere Fuuki Iin to Kinpatsu", cfg))
    assert out == "ツンデレ風紀委員と金髪"
    assert sent_sys == [_TRANSLITERATE_SYSTEM_PROMPT]
