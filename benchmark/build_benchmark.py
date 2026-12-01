"""Build benchmark v2: full-cover queries (the real user scenario) + a few hard crops."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat

_REPO_GUESS = Path(__file__).resolve().parent.parent
REPO_ROOT = Path(os.environ.get("JM_REPO_ROOT") or _REPO_GUESS)
sys.path.insert(0, str(REPO_ROOT))

from app.config import AppConfig
from app.jm.client import JmClientWrapper
from app.jm.matcher import normalize_work_group_key

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

BENCH_DIR = Path(__file__).resolve().parent
CASES_DIR = BENCH_DIR / "cases_v2"
JM_THUMBS_DIR = BENCH_DIR / "jm_cache_v2"
MANIFEST_PATH = BENCH_DIR / "manifest_v2.json"

# Albums already consumed by the v1 suite, plus the older 8-case suite.
PREVIOUS_SUITE_ALBUMS = {
    "187512", "1241772", "1251638", "1256181", "1314782", "628366", "1242994", "286368",
    "1236729", "1243230", "1238145", "1282246", "1257788", "1257669", "1020319",
    "1209081", "1223923", "1246716", "1227056", "627212", "1254275", "1244020", "295854",
}

PLACEHOLDER_AUTHORS = {"", "-", "n/a", "unknown", "不確定", "不确定", "无", "無", "禁漫娘", "佚名"}

FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"


def _font(size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONT_PATH, size)
    except Exception:
        return ImageFont.load_default()


def _contrast_ok(img: Image.Image, min_std: float) -> bool:
    if min(img.size) < 200:
        return False
    return ImageStat.Stat(img.convert("L")).stddev[0] >= min_std


def _fit_long_edge(img: Image.Image, max_edge: int) -> Image.Image:
    w, h = img.size
    longest = max(w, h)
    if longest <= max_edge:
        return img
    scale = max_edge / longest
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)


def _make_mobile_frame(cover: Image.Image, dark: bool = True) -> Image.Image:
    """Paste the WHOLE cover into a phone screenshot frame - no cropping."""
    canvas_w = 900
    top_h, bot_h, pad = 108, 114, 28
    inner_w = canvas_w - pad * 2
    scale = inner_w / cover.width
    inner_h = max(1, int(round(cover.height * scale)))
    work = cover.convert("RGB").resize((inner_w, inner_h), Image.Resampling.LANCZOS)

    bg = (12, 14, 18) if dark else (246, 247, 250)
    fg = (232, 236, 242) if dark else (30, 34, 42)
    icon_fg = (190, 194, 204) if dark else (92, 98, 112)

    canvas = Image.new("RGB", (canvas_w, inner_h + top_h + bot_h), bg)
    canvas.paste(work, (pad, top_h))
    draw = ImageDraw.Draw(canvas)
    draw.text((28, 34), "23:42" if dark else "14:15", fill=fg, font=_font(28))
    draw.text((canvas_w - 135, 34), "cover" if dark else "cover", fill=fg, font=_font(28))
    by0 = top_h + inner_h
    draw.rectangle([42, by0 + 74, 72, by0 + 96], fill=icon_fg)
    draw.rectangle([canvas_w - 76, by0 + 74, canvas_w - 42, by0 + 96], fill=icon_fg)
    return canvas


def _crop_rel(img: Image.Image, x: float, y: float, w_frac: float, h_frac: float) -> Image.Image:
    w, h = img.size
    left = max(0, int(round(x * w)))
    top = max(0, int(round(y * h)))
    right = min(w, int(round((x + w_frac) * w)))
    bottom = min(h, int(round((y + h_frac) * h)))
    return img.crop((left, top, right, bottom))


SCENARIOS: list[dict[str, Any]] = [
    # ---- A: full-resolution cover, untouched composition ----
    {"case_id": "V01", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["大噓", "ささちん", "復八磨直兎"]},
    {"case_id": "V02", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["師走の翁", "翁計畫", "我係日本人"]},
    {"case_id": "V03", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["なぱた", "Cat FooD", "あいとまとこ"]},
    {"case_id": "V04", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["高嶋しょあ", "HIGH：LAND", "嶋しょあ"]},
    {"case_id": "V05", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["きょくちょ", "でらうえあ", "丸真"]},
    {"case_id": "V06", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["DISTANCE", "Eukio", "Keise."]},
    {"case_id": "V07", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["みさお。", "たまきみさお", "みさおか"]},
    {"case_id": "V08", "variant": "cover_full", "expect_recall": True, "difficulty": "easy", "quality": 92, "queries": ["魚山ケイジ", "伊月クロ", "西條サトル"]},
    # ---- B: JM thumbnail as-is (low-quality repost) ----
    {"case_id": "V09", "variant": "cover_thumb", "expect_recall": True, "difficulty": "medium", "quality": 62, "queries": ["翠野タヌキ", "ひらやん", "みぞね"]},
    {"case_id": "V10", "variant": "cover_thumb", "expect_recall": True, "difficulty": "medium", "quality": 62, "queries": ["INAGO", "夢乃狸", "やまこんぶ"]},
    {"case_id": "V11", "variant": "cover_thumb", "expect_recall": True, "difficulty": "medium", "quality": 62, "queries": ["雛咲葉", "ウシハシル", "しのはらしのめ"]},
    {"case_id": "V12", "variant": "cover_thumb", "expect_recall": True, "difficulty": "medium", "quality": 62, "queries": ["はまじあき", "藤島真ノ介", "ましまる"]},
    {"case_id": "V13", "variant": "cover_thumb", "expect_recall": True, "difficulty": "medium", "quality": 62, "queries": ["武者サブ", "fu-ta", "こしの"]},
    # ---- C: whole cover inside a phone screenshot ----
    {"case_id": "V14", "variant": "cover_mobile", "expect_recall": True, "difficulty": "medium", "quality": 88, "queries": ["YU", "浦井民", "鳩麥月々"]},
    {"case_id": "V15", "variant": "cover_mobile", "expect_recall": True, "difficulty": "medium", "quality": 88, "queries": ["鶴山ミト", "ほかまみつり", "ろんどんこ"]},
    {"case_id": "V16", "variant": "cover_mobile", "expect_recall": True, "difficulty": "medium", "quality": 88, "queries": ["あくびにうむ", "獅子千丸", "ポンスケ"]},
    {"case_id": "V17", "variant": "cover_mobile", "expect_recall": True, "difficulty": "medium", "quality": 88, "queries": ["前島龍", "のぎぐちこひろ", "伊月クロ"]},
    # ---- D: full interior page, no crop ----
    {"case_id": "V18", "variant": "page_full", "expect_recall": True, "difficulty": "medium", "quality": 84, "queries": ["しゅにち", "づす", "やえむぐら"]},
    {"case_id": "V19", "variant": "page_full", "expect_recall": True, "difficulty": "medium", "quality": 84, "queries": ["イロリ", "くれりて", "はるまれ"]},
    {"case_id": "V20", "variant": "page_full", "expect_recall": True, "difficulty": "medium", "quality": 84, "queries": ["むおと", "まめおじたん", "ゆる"]},
    {"case_id": "V21", "variant": "page_full", "expect_recall": True, "difficulty": "medium", "quality": 84, "queries": ["ぽんたろ", "溫野りょく", "ヤユヨろん"]},
    {"case_id": "V22", "variant": "page_full", "expect_recall": True, "difficulty": "medium", "quality": 84, "queries": ["柿野なしこ", "うこ", "イシマリユウヤ"]},
    # ---- E: hard crops kept as a stress control ----
    {"case_id": "V23", "variant": "page_crop", "expect_recall": False, "difficulty": "hard", "quality": 82, "queries": ["RAYMON", "UFUFU", "HHH"]},
    {"case_id": "V24", "variant": "page_crop", "expect_recall": False, "difficulty": "hard", "quality": 82, "queries": ["復八磨直兎", "ささちん", "そら豆さん"]},
    {"case_id": "V25", "variant": "page_crop", "expect_recall": False, "difficulty": "hard", "quality": 82, "queries": ["わいら", "爺わら", "ひらやん"]},
]


async def _collect_flat_pages(aid: str, jm: JmClientWrapper, cfg: AppConfig, max_chapters: int = 2) -> list[Any]:
    chapters = await jm.get_album_chapters(aid, cfg)
    if not chapters:
        return []
    flat: list[Any] = []
    for ch in chapters[:max_chapters]:
        imgs = await jm.get_photo_images(ch["photo_id"], cfg)
        flat.extend(imgs)
    return flat


def _render_variant(variant: str, cover: Image.Image, page: Image.Image | None) -> Image.Image | None:
    # cover_full / cover_mobile need the high-resolution page image: JM's stored
    # thumbnail is only ~400px, which would collapse this tier into cover_thumb.
    if variant == "cover_full":
        return _fit_long_edge((page or cover).convert("RGB"), 1400)
    if variant == "cover_thumb":
        return cover.convert("RGB")
    if variant == "cover_mobile":
        return _make_mobile_frame(_fit_long_edge((page or cover).convert("RGB"), 760), dark=True)
    if variant == "page_full" and page is not None:
        return _fit_long_edge(page.convert("RGB"), 1400)
    if variant == "page_crop" and page is not None:
        return _crop_rel(page.convert("RGB"), 0.16, 0.20, 0.60, 0.46)
    return None


async def _pick_album_and_image(
    spec: dict[str, Any],
    jm: JmClientWrapper,
    cfg: AppConfig,
    used_albums: set[str],
    used_authors: set[str],
) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = []
    for q in spec["queries"]:
        try:
            candidates.extend(await jm.search(q, cfg, page=1))
        except Exception:
            continue

    seen_aid: set[str] = set()
    filtered: list[dict[str, Any]] = []
    for row in candidates:
        aid = str(row.get("album_id") or "").strip()
        if not aid.isdigit() or aid in used_albums or aid in seen_aid:
            continue
        author = str(row.get("author") or "").strip()
        if author.casefold() in PLACEHOLDER_AUTHORS or author.casefold() in used_authors:
            continue
        title = str(row.get("title") or "").strip()
        if not title or len(title) < 6:
            continue
        seen_aid.add(aid)
        filtered.append(row)

    variant = spec["variant"]
    for row in filtered[:30]:
        aid = str(row["album_id"])
        try:
            detail = await jm.get_album_detail(aid, cfg)
            if not detail:
                continue
            author = str(detail.get("author") or row.get("author") or "").strip()
            title = str(detail.get("title") or row.get("title") or "").strip()
            if not author or not title or author.casefold() in PLACEHOLDER_AUTHORS:
                continue
            if author.casefold() in used_authors:
                continue

            cover_path = await jm.get_cover_path(aid, cfg)
            with Image.open(cover_path) as fh:
                cover = fh.convert("RGB").copy()
            if not _contrast_ok(cover, 18.0):
                continue

            page_im: Image.Image | None = None
            page_idx = 0
            total_pages = 0
            if variant.startswith("page_") or variant in ("cover_full", "cover_mobile"):
                imgs = await _collect_flat_pages(aid, jm, cfg)
                total_pages = len(imgs)
                if total_pages < 6:
                    continue
                if variant in ("cover_full", "cover_mobile"):
                    offsets = [0, 1, 2]
                else:
                    offsets = [max(2, total_pages // 2), max(3, total_pages // 3), 4, 5]
                for idx in offsets:
                    if idx >= total_pages:
                        continue
                    cand = await jm.fetch_page_image(imgs[idx], cfg)
                    if cand is None:
                        continue
                    if not _contrast_ok(cand, 26.0):
                        continue
                    page_im = cand
                    page_idx = idx + 1
                    break
                if page_im is None:
                    continue

            out_img = _render_variant(variant, cover, page_im)
            if out_img is None or not _contrast_ok(out_img, 18.0):
                continue

            CASES_DIR.mkdir(parents=True, exist_ok=True)
            out_path = CASES_DIR / f"{spec['case_id']}.jpg"
            out_img.save(out_path, format="JPEG", quality=int(spec["quality"]), optimize=True)

            used_albums.add(aid)
            used_authors.add(author.casefold())
            return {
                "case_id": spec["case_id"],
                "scenario": f"{spec['case_id']}_{variant}",
                "variant": variant,
                "expect_recall": spec["expect_recall"],
                "difficulty": spec["difficulty"],
                "album_id": aid,
                "title": title,
                "author": author,
                "work_key": normalize_work_group_key(title),
                "page_index": page_idx,
                "total_pages": total_pages,
                "image_size": list(out_img.size),
                "image_file": f"cases_v2/{spec['case_id']}.jpg",
            }
        except Exception:
            continue

    raise RuntimeError(f"no album matched for {spec['case_id']}")


async def main() -> None:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(proxy_mode="custom", custom_proxy="http://127.0.0.1:7897", request_timeout=25)
    jm = JmClientWrapper(thumbs_dir=JM_THUMBS_DIR)
    try:
        conn = await jm.test_connection(cfg)
        print("JM connection:", conn, flush=True)
        if not conn.get("ok"):
            raise RuntimeError(f"JM unreachable: {conn}")

        used_albums = set(PREVIOUS_SUITE_ALBUMS)
        used_authors: set[str] = set()
        cases: list[dict[str, Any]] = []
        failures: list[str] = []
        for spec in SCENARIOS:
            try:
                item = await _pick_album_and_image(spec, jm, cfg, used_albums, used_authors)
            except Exception as exc:
                failures.append(f"{spec['case_id']}: {exc}")
                print(f"[{spec['case_id']}] FAILED {exc}", flush=True)
                continue
            cases.append(item)
            print(
                f"[{item['case_id']}] {item['variant']:14s} jm={item['album_id']:>8s} "
                f"size={str(item['image_size']):14s} p{item['page_index']}/{item['total_pages']} "
                f"| {item['author'][:18]:18s} | {item['title'][:46]}",
                flush=True,
            )

        MANIFEST_PATH.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nSaved {len(cases)} cases -> {MANIFEST_PATH}", flush=True)
        if failures:
            print("FAILURES:\n  " + "\n  ".join(failures), flush=True)
    finally:
        shutil.rmtree(JM_THUMBS_DIR, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
