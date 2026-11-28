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
