"""Unit tests for rare OCR dialogue web query selection and Bing SERP parsing."""

from __future__ import annotations

import asyncio

from app.config import AppConfig
from app.engines.dialogue_web import (
    parse_bing_web_results,
    search_dialogue_web,
    select_rare_dialogue_queries,
)
from app.engines.models import EngineResult, UpstreamHit


def test_select_rare_dialogue_queries_prefers_distinctive_dialogue_and_skips_filler():
    results = [
        EngineResult(
            engine="ocr",
            status="ok",
            hits=[
                UpstreamHit(engine="ocr", title="左右閱讀", extra={"raw_text": "左右閱讀"}),
                UpstreamHit(engine="ocr", title="不要这样", extra={"raw_text": "我是不要这样"}),
                UpstreamHit(engine="ocr", title="カタカナ固有名詞", extra={"raw_text": "カタカナ固有名詞だぞ"}),
                UpstreamHit(
                    engine="ocr",
                    title="無修正作品",
                    extra={"raw_text": "[星空漢化組] 秘密の放課後"},
                ),
                UpstreamHit(
                    engine="ocr",
                    title="一般台詞テキスト",
                    extra={"raw_text": "一般台詞テキスト"},
                ),
            ],
        )
    ]
    picked = select_rare_dialogue_queries(results, max_queries=2)
    assert len(picked) == 2
    assert "[星空漢化組] 秘密の放課後" in picked
    assert any("カタカナ固有名詞" in q for q in picked)
    assert all("左右閱讀" not in q and "不要这样" not in q for q in picked)


def test_parse_bing_web_results_keeps_comic_hits_and_drops_generic_noise():
    sample_html = """
    <html><body><ol id="b_results">
      <li class="b_algo">
        <h2><a href="https://e-hentai.org/g/123456/abcdef/">[テスト作者] 秘密の放課後</a></h2>
      </li>
      <li class="b_algo">
        <h2><a href="https://blog.example.org/post/1">[星空漢化組] 冷门同人本搬运</a></h2>
      </li>
      <li class="b_algo">
        <h2><a href="https://en.wikipedia.org/wiki/Sample">Wikipedia Article</a></h2>
      </li>
      <li class="b_algo">
        <h2><a href="https://www.bing.com/images">Bing Visual Search</a></h2>
      </li>
    </ol></body></html>
    """
    hits = parse_bing_web_results(sample_html)
    assert len(hits) == 2
    assert [h.title for h in hits] == [
        "[テスト作者] 秘密の放課後",
        "[星空漢化組] 冷门同人本搬运",
    ]
    assert all(h.extra.get("dialogue_web") is True for h in hits)
    assert all("台词反查" in h.source_site for h in hits)


def test_search_dialogue_web_empty_phrases_returns_empty():
    res = asyncio.run(search_dialogue_web([], AppConfig()))
    assert res.engine == "bing"
    assert res.status == "empty"
    assert res.hits == []
