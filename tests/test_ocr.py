"""Unit tests for offline manga OCR clue extraction."""

import asyncio
import io

from PIL import Image, ImageDraw, ImageFont

from app.config import AppConfig
from app.engines.ocr import extract_ocr_clues_from_lines, search_ocr


def test_extract_ocr_clues_from_lines_filters_ui_and_extracts_entities():
    lines = [
        ("23:19", 0.95),
        ("左右閱讀", 0.94),
        ("章節", 0.92),
        ("2 — 30", 0.89),
        ("神聖騎士狄安娜的墮落 [い〜どぅ〜]", 0.88),
        ("我是神聖騎士", 0.86),
        ("狄安娜", 0.84),
        ("作為教會的尖兵", 0.81),
    ]
    hits = extract_ocr_clues_from_lines(lines)
    titles = [h.title for h in hits]
    assert "神聖騎士狄安娜的墮落" in titles
    # normalize_unicode folds U+301C to ASCII '~' so JM's literal substring search matches.
    assert any(h.author == "い~どぅ~" for h in hits)
    assert "神聖騎士 狄安娜" in titles
    assert "狄安娜" in titles
    assert all(bad not in titles for bad in ("23:19", "左右閱讀", "章節", "2 — 30"))


def test_search_ocr_reads_crisp_manga_panel():
    im = Image.new("RGB", (900, 1200), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 36)
    except Exception:
        font = ImageFont.load_default()
    draw.text((40, 30), "神聖騎士狄安娜的墮落", fill=(20, 20, 20), font=font)
    for idx, ch in enumerate("狄安娜"):
        draw.text((620, 260 + idx * 44), ch, fill=(10, 10, 10), font=font)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    res = asyncio.run(search_ocr(buf.getvalue(), AppConfig()))
    assert res.status == "ok"
    assert any("狄安娜" in h.title for h in res.hits)


def test_trailing_colon_and_ad_banners_rejected():
    lines = [
        ("魔物的交中度逼:", 0.78),
        ("免實短剧 黄果漫剧", 0.91),
        ("免實短剧", 0.90),
        ("黄果漫剧", 0.89),
        ("神聖士狄安娜", 0.85),
        ("狄安娜", 0.83),
    ]
    hits = extract_ocr_clues_from_lines(lines)
    titles = [h.title for h in hits]

    assert not any(h.similarity == 92.0 and "魔物" in h.title for h in hits)
    assert all("短剧" not in t and "漫剧" not in t and "黄果" not in t for t in titles)
    assert "狄安娜" in titles


def test_search_ocr_tall_phone_screenshot_header_strip():
    im = Image.new("RGB", (900, 1950), (18, 20, 26))
    draw = ImageDraw.Draw(im)
    # Dark phone header bar at ~7% height + light manga body below
    draw.rectangle([20, 120, 880, 220], fill=(24, 26, 32))
    draw.rectangle([40, 260, 860, 1750], fill=(245, 245, 245))
    try:
        header_font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 22)
        body_font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 36)
    except Exception:
        header_font = ImageFont.load_default()
        body_font = ImageFont.load_default()

    draw.text((80, 155), "神聖騎士狄安娜的贖罪 [い～どぅ～]", fill=(242, 244, 248), font=header_font)
    draw.text((160, 420), "我是神聖騎士狄安娜", fill=(15, 15, 15), font=body_font)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    res = asyncio.run(search_ocr(buf.getvalue(), AppConfig()))
    assert res.status == "ok"
    assert res.elapsed_ms < 10000
    assert any("狄安娜" in h.title for h in res.hits)


def test_ocr_extracts_latin_author_watermarks_without_ui_false_positives():
    from app.jm.clue_extractor import extract_clues_from_hits

    lines = [
        ("@Amiyako_art", 0.91),
        ("by Takashima", 0.88),
        ("pixiv: user_01", 0.89),
        ("@gmail.com", 0.92),
        ("by unknown", 0.90),
        ("Click settings", 0.93),
    ]
    hits = extract_ocr_clues_from_lines(lines)
    authors = [h.author for h in hits if h.author]
    assert "Amiyako_art" in authors
    assert "Takashima" in authors
    assert "user_01" in authors
    assert all(bad not in authors for bad in ("gmail.com", "gmail", "unknown", "settings"))
    assert all(h.similarity == 82.0 for h in hits if h.author in {"Amiyako_art", "Takashima", "user_01"})

    _, clues = extract_clues_from_hits(hits)
    clue_kinds = {c.query: c.kind for c in clues}
    assert clue_kinds.get("Amiyako_art") == "author"
    assert clue_kinds.get("Takashima") == "author"


def test_ocr_caches_normalized_text_boxes_for_textless_retry():
    from app.engines.ocr import get_cached_ocr_text_boxes

    im = Image.new("RGB", (600, 800), (245, 245, 245))
    draw = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 36)
    except Exception:
        font = ImageFont.load_default()
    draw.text((80, 160), "神聖騎士狄安娜", fill=(15, 15, 15), font=font)

    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=92)
    img_bytes = buf.getvalue()

    res = asyncio.run(search_ocr(img_bytes, AppConfig()))
    assert res.status == "ok"
    boxes = get_cached_ocr_text_boxes(img_bytes)
    assert len(boxes) >= 1
    for x0, y0, x1, y1 in boxes:
        assert 0.0 <= x0 < x1 <= 1.0
        assert 0.0 <= y0 < y1 <= 1.0


def test_ocr_ignores_scanlation_credit_lines_but_keeps_colon_titles():
    lines = [
        ("翻译:比狼少", 0.94),
        ("嵌字:啾比猪比", 0.92),
        ("校對：测试君", 0.91),
        ("修图: 夜猫", 0.90),
        ("秘密温泉:混汤旅馆", 0.93),
    ]
    hits = extract_ocr_clues_from_lines(lines)
    titles = [h.title for h in hits]
    assert "秘密温泉:混汤旅馆" in titles
    for bad in ("翻译:比狼少", "嵌字:啾比猪比", "校對：测试君", "修图: 夜猫"):
        assert bad not in titles
