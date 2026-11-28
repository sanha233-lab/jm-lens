"""Local WD14 ONNX anime character & visual tag engine with lazy HuggingFace/mirror download."""

from __future__ import annotations

import asyncio
import csv
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from PIL import Image

from app.config import AppConfig
from app.engines.models import EngineResult, UpstreamHit
from app.image_utils import load_image_from_bytes
from app.paths import get_models_dir

WD14_MODEL_ID = "wd-vit-tagger-v3"
WD14_HF_REPO = "SmilingWolf/wd-vit-tagger-v3"
WD14_INPUT_SIZE = 448

HF_BASES = (
    "https://huggingface.co",
    "https://hf-mirror.com",
)

DANBOORU_SERIES_MAP: dict[str, tuple[str, str]] = {
    "kancolle": ("艦これ", "舰队收藏"),
    "kantai_collection": ("艦これ", "舰队收藏"),
    "azur_lane": ("アズールレーン", "碧蓝航线"),
    "blue_archive": ("ブルーアーカイブ", "碧蓝档案"),
    "genshin_impact": ("原神", "原神"),
    "touhou": ("東方", "东方"),
    "fate/grand_order": ("FGO", "Fate"),
    "fate": ("Fate", "Fate"),
    "arknights": ("アークナイツ", "明日方舟"),
    "honkai:_star_rail": ("崩壊スターレイル", "崩坏星穹铁道"),
    "honkai_impact_3rd": ("崩壊3rd", "崩坏3"),
    "hololive": ("ホロライブ", "hololive"),
    "idolmaster": ("アイドルマスター", "偶像大师"),
    "idolmaster_cinderella_girls": ("デレマス", "偶像大师灰姑娘"),
    "pokemon": ("ポケモン", "宝可梦"),
    "princess_connect!": ("プリコネ", "公主连结"),
    "umamusume": ("ウマ娘", "赛马娘"),
    "nikke": ("NIKKE", "胜利女神"),
    "goddess_of_victory:_nikke": ("NIKKE", "胜利女神"),
    "zenless_zone_zero": ("ゼンレスゾーンゼロ", "绝区零"),
    "lycoris_recoil": ("リコリス・リコイル", "莉可丽丝"),
    "bocchi_the_rock!": ("ぼっち・ざ・ろっく", "孤独摇滚"),
    "frieren_beyond_journey's_end": ("葬送のフリーレン", "葬送的芙莉莲"),
    "sousou_no_frieren": ("葬送のフリーレン", "葬送的芙莉莲"),
    "chainsaw_man": ("チェンソーマン", "电锯人"),
    "spy_x_family": ("SPY×FAMILY", "间谍过家家"),
    "neon_genesis_evangelion": ("エヴァ", "EVA"),
    "re:zero": ("リゼロ", "Re:0"),
    "vocaloid": ("VOCALOID", "V家"),
    "bang_dream!": ("バンドリ", "邦邦"),
    "love_live!": ("ラブライブ", "LoveLive"),
    "project_sekai": ("プロセカ", "世界计划"),
    "wuthering_waves": ("鳴潮", "鸣潮"),
    "girl's_frontline": ("ドルフロ", "少女前线"),
    "girls'_frontline": ("ドルフロ", "少女前线"),
    "overwatch": ("オーバーウォッチ", "守望先锋"),
    "persona_5": ("ペルソナ5", "女神异闻录5"),
    "nier:_automata": ("ニーア", "尼尔"),
    "league_of_legends": ("LoL", "英雄联盟"),
    "one_piece": ("ワンピース", "海贼王"),
    "naruto": ("ナルト", "火影忍者"),
    "bleach": ("BLEACH", "死神"),
    "kimetsu_no_yaiba": ("鬼滅の刃", "鬼灭之刃"),
    "jujutsu_kaisen": ("呪術廻戦", "咒术回战"),
    "my_hero_academia": ("ヒロアカ", "我的英雄学院"),
}

DANBOORU_CHARACTER_FALLBACK: dict[str, tuple[str, str]] = {
    "inazuma_(kancolle)": ("電", "艦これ"),
    "ikazuchi_(kancolle)": ("雷", "艦これ"),
    "hibiki_(kancolle)": ("響", "艦これ"),
    "akatsuki_(kancolle)": ("暁", "艦これ"),
    "kashima_(kancolle)": ("鹿島", "艦これ"),
    "shimakaze_(kancolle)": ("島風", "艦これ"),
    "atago_(kancolle)": ("愛宕", "艦これ"),
    "takao_(kancolle)": ("高雄", "艦これ"),
    "taihou_(kancolle)": ("大鳳", "艦これ"),
    "amatsukaze_(kancolle)": ("天津風", "艦これ"),
    "prinz_eugen_(kancolle)": ("プリンツ・オイゲン", "艦これ"),
    "hatsune_miku": ("初音ミク", "VOCALOID"),
    "hakurei_reimu": ("博麗霊夢", "東方"),
    "kirisame_marisa": ("霧雨魔理沙", "東方"),
    "remilia_scarlet": ("レミリア", "東方"),
    "flandre_scarlet": ("フランドール", "東方"),
    "izayoi_sakuya": ("十六夜咲夜", "東方"),
    "kochiya_sanae": ("東風谷早苗", "東方"),
    "astolfo_(fate)": ("アストルフォ", "FGO"),
    "artoria_pendragon_(fate)": ("アルトリア", "Fate"),
    "jeanne_d'arc_(fate)": ("ジャンヌ", "FGO"),
    "mash_kyrielight": ("マシュ", "FGO"),
    "belfast_(azur_lane)": ("ベルファスト", "アズールレーン"),
    "taihou_(azur_lane)": ("大鳳", "アズールレーン"),
    "bremerton_(azur_lane)": ("ブレマートン", "アズールレーン"),
    "formidable_(azur_lane)": ("フォーミダブル", "アズールレーン"),
    "hoshino_(blue_archive)": ("ホシノ", "ブルーアーカイブ"),
    "shiroko_(blue_archive)": ("シロコ", "ブルーアーカイブ"),
    "asuna_(blue_archive)": ("アスナ", "ブルーアーカイブ"),
    "karin_(blue_archive)": ("カリン", "ブルーアーカイブ"),
    "yuuka_(blue_archive)": ("ユウカ", "ブルーアーカイブ"),
    "arona_(blue_archive)": ("アロナ", "ブルーアーカイブ"),
    "ganyu_(genshin_impact)": ("甘雨", "原神"),
    "hu_tao_(genshin_impact)": ("胡桃", "原神"),
    "raiden_shogun": ("雷電将軍", "原神"),
    "furina_(genshin_impact)": ("フリーナ", "原神"),
}

DANBOORU_GENERAL_TAG_CN: dict[str, str] = {
    "maid": "女僕",
    "maid_headdress": "女僕",
    "twintails": "雙馬尾",
    "short_twintails": "雙馬尾",
    "animal_ears": "獸耳",
    "cat_ears": "貓耳",
    "fox_ears": "狐耳",
    "bunny_ears": "兔女郎",
    "playboy_bunny": "兔女郎",
    "swimsuit": "泳裝",
    "bikini": "泳裝",
    "school_uniform": "制服",
    "serafuku": "水手服",
    "sailor_collar": "水手服",
    "pantyhose": "連褲襪",
    "black_legwear": "黑絲",
    "thighhighs": "過膝襪",
    "glasses": "眼鏡",
    "nun": "修女",
    "elf": "精靈",
    "pointy_ears": "精靈",
    "large_breasts": "巨乳",
    "huge_breasts": "巨乳",
    "small_breasts": "貧乳",
    "loli": "蘿莉",
    "succubus": "魅魔",
    "horns": "惡魔",
    "demon_horns": "惡魔",
    "wings": "天使",
    "halo": "天使",
    "kimono": "和服",
    "lingerie": "內衣",
    "nurse": "護士",
    "office_lady": "OL",
    "collar": "項圈",
}

SKIP_GENERAL_TAGS = frozenset({
    "1girl",
    "2girls",
    "multiple_girls",
    "1boy",
    "solo",
    "monochrome",
    "greyscale",
    "comic",
    "speech_bubble",
    "english_text",
    "chinese_text",
    "japanese_text",
    "translated",
    "looking_at_viewer",
    "blush",
    "open_mouth",
    "smile",
    "simple_background",
    "white_background",
    "upper_body",
    "portrait",
})

CJK_OR_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")

_DL_LOCK = threading.Lock()
_DL_STATE: dict[str, Any] = {
    "downloading": False,
    "progress_pct": 0.0,
    "downloaded_mb": 0.0,
    "total_mb": 0.0,
    "error": "",
}
_BG_TASKS: set[asyncio.Task[None]] = set()

_SESSION_LOCK = threading.Lock()
_CACHED_SESSION: Any = None
_CACHED_TAGS: list[tuple[str, str]] | None = None
_WIKI_CACHE: dict[str, tuple[str, str]] = {}


def get_wd14_dir() -> Path:
    return get_models_dir() / WD14_MODEL_ID


def _model_paths() -> tuple[Path, Path]:
    base = get_wd14_dir()
    return base / "model.onnx", base / "selected_tags.csv"


def _is_installed_unlocked() -> tuple[bool, float]:
    model_path, tags_path = _model_paths()
    installed = (
        model_path.is_file()
        and tags_path.is_file()
        and model_path.stat().st_size > 10_000_000
        and tags_path.stat().st_size > 1_000
    )
    size_mb = round(model_path.stat().st_size / (1024 * 1024), 1) if model_path.is_file() else 0.0
    return installed, size_mb


def get_wd14_status() -> dict[str, Any]:
    """Return install & live download state for the local WD14 ONNX model."""
    with _DL_LOCK:
        installed, size_mb = _is_installed_unlocked()
        snap = dict(_DL_STATE)
    return {
        "installed": installed,
        "model_id": WD14_MODEL_ID,
        "repo": WD14_HF_REPO,
        "model_dir": str(get_wd14_dir()),
        "size_mb": size_mb,
        **snap,
    }


def _download_one_file(
    client: httpx.Client,
    filename: str,
    dest: Path,
    base_offset_mb: float,
    est_total_mb: float,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    last_exc: Exception | None = None

    for base_url in HF_BASES:
        url = f"{base_url}/{WD14_HF_REPO}/resolve/main/{filename}"
        try:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                header_len = int(resp.headers.get("content-length") or 0)
                total_mb = round(base_offset_mb + (header_len / (1024 * 1024)), 1) if header_len > 0 else est_total_mb
                written = 0
                with tmp.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        written += len(chunk)
                        cur_mb = base_offset_mb + (written / (1024 * 1024))
                        pct = min(99.5, round((cur_mb / max(1.0, total_mb)) * 100.0, 1))
                        with _DL_LOCK:
                            _DL_STATE["downloaded_mb"] = round(cur_mb, 1)
                            _DL_STATE["total_mb"] = total_mb
                            _DL_STATE["progress_pct"] = pct
            tmp.replace(dest)
            return
        except Exception as exc:
            last_exc = exc
            if tmp.is_file():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    if last_exc is not None:
        raise last_exc


def _run_download_locked(cfg: AppConfig) -> dict[str, Any]:
    model_path, tags_path = _model_paths()
    proxy = cfg.resolve_proxy()
    try:
        with httpx.Client(
            proxy=proxy,
            timeout=httpx.Timeout(connect=20.0, read=120.0, write=30.0, pool=30.0),
            follow_redirects=True,
        ) as client:
            if not tags_path.is_file() or tags_path.stat().st_size < 1_000:
                _download_one_file(client, "selected_tags.csv", tags_path, 0.0, 361.3)
            if not model_path.is_file() or model_path.stat().st_size < 10_000_000:
                _download_one_file(client, "model.onnx", model_path, 0.3, 361.3)
        with _DL_LOCK:
            _DL_STATE.update({"downloading": False, "progress_pct": 100.0, "error": ""})
    except Exception as exc:
        with _DL_LOCK:
            _DL_STATE.update({"downloading": False, "error": str(exc)[:180]})
        raise
    return get_wd14_status()


def _claim_download_slot() -> dict[str, Any] | None:
    """Atomically reserve the download slot under lock; returns current status if already installed/active."""
    with _DL_LOCK:
        installed, size_mb = _is_installed_unlocked()
        if installed or _DL_STATE["downloading"]:
            return {
                "installed": installed,
                "model_id": WD14_MODEL_ID,
                "repo": WD14_HF_REPO,
                "model_dir": str(get_wd14_dir()),
                "size_mb": size_mb,
                **dict(_DL_STATE),
            }
        _DL_STATE.update(
            {
                "downloading": True,
                "progress_pct": 0.0,
                "downloaded_mb": 0.0,
                "total_mb": 361.3,
                "error": "",
            }
        )
    return None


def download_wd14_model_sync(cfg: AppConfig) -> dict[str, Any]:
    """Synchronously download selected_tags.csv and model.onnx into data/models/."""
    existing = _claim_download_slot()
    if existing is not None:
        return existing
    return _run_download_locked(cfg)


def start_wd14_download(cfg: AppConfig) -> dict[str, Any]:
    """Launch background async task downloading WD14 weights if not already active."""
    existing = _claim_download_slot()
    if existing is not None:
        return existing

    async def _runner() -> None:
        try:
            await asyncio.to_thread(_run_download_locked, cfg)
        except Exception:
            pass

    task = asyncio.create_task(_runner(), name="wd14-download")
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return get_wd14_status()


def preprocess_wd14_image(img: Image.Image) -> np.ndarray:
    """
    Preprocess an input image per SmilingWolf wd-vit-tagger-v3 specification:
    1) Alpha/non-RGB composited onto white background
    2) Padded to square with white (255, 255, 255)
    3) Bicubic resize to 448x448
    4) Convert RGB -> BGR float32 in [0, 255] with NHWC shape (1, 448, 448, 3)
    """
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    rgb = Image.alpha_composite(bg, rgba).convert("RGB")
    w, h = rgb.size
    side = max(w, h)
    square = Image.new("RGB", (side, side), (255, 255, 255))
    square.paste(rgb, ((side - w) // 2, (side - h) // 2))
    resized = square.resize((WD14_INPUT_SIZE, WD14_INPUT_SIZE), Image.Resampling.BICUBIC)
    arr_rgb = np.asarray(resized, dtype=np.float32)
    arr_bgr = arr_rgb[:, :, ::-1]
    return np.expand_dims(arr_bgr, axis=0).copy()


def _load_wd14_runtime() -> tuple[Any, list[tuple[str, str]]]:
    global _CACHED_SESSION, _CACHED_TAGS
    with _SESSION_LOCK:
        if _CACHED_SESSION is not None and _CACHED_TAGS is not None:
            return _CACHED_SESSION, _CACHED_TAGS
        import onnxruntime as ort

        model_path, tags_path = _model_paths()
        with tags_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            tags = [(str(row.get("name") or ""), str(row.get("category") or "0")) for row in reader]

        sess_opts = ort.SessionOptions()
        sess_opts.inter_op_num_threads = 2
        sess_opts.intra_op_num_threads = 4
        # Load raw bytes to remain 100% immune to non-ASCII Windows installation paths
        session = ort.InferenceSession(model_path.read_bytes(), sess_options=sess_opts, providers=["CPUExecutionProvider"])
        _CACHED_SESSION = session
        _CACHED_TAGS = tags
        return _CACHED_SESSION, _CACHED_TAGS


def parse_danbooru_character_tag(raw_tag: str) -> tuple[str, str, str]:
    """
    Extract (char_jp_or_en, series_jp, series_cn) from a Danbooru character tag
    like 'inazuma_(kancolle)' using built-in maps cleanly before wiki enrichment.
    """
    raw = raw_tag.strip()
    m = re.match(r"^(.+?)\_\(([^()]+)\)$", raw)
    char_part = m.group(1) if m else raw
    series_key = m.group(2) if m else ""
    series_jp, series_cn = DANBOORU_SERIES_MAP.get(series_key, ("", ""))

    if raw in DANBOORU_CHARACTER_FALLBACK:
        char_jp, fb_series = DANBOORU_CHARACTER_FALLBACK[raw]
        return char_jp, series_jp or fb_series, series_cn

    if not series_jp and series_key:
        pretty_series = series_key.replace("_", " ").strip()
        series_jp = pretty_series
    pretty_char = char_part.replace("_", " ").strip()
    return pretty_char, series_jp, series_cn


def _pick_cjk_name_from_wiki(other_names: list[str]) -> str:
    """Pick cleanest Japanese/CJK character alias from Danbooru wiki other_names list."""
    cjk_names = []
    for raw in other_names:
        s = re.sub(r"\([^)]*\)|（[^）]*）", "", str(raw or "")).strip()
        if s and CJK_OR_KANA_RE.search(s) and 1 <= len(s) <= 14:
            cjk_names.append(s)
    if not cjk_names:
        return ""
    # Prefer 2..8 char kanji/katakana full names over 1-char fragments when available
    with_kanji = [n for n in cjk_names if re.search(r"[\u4e00-\u9fffァ-ヶー]", n)]
    full_len = [n for n in with_kanji if 2 <= len(n) <= 8]
    pool = full_len or with_kanji or cjk_names
    pool.sort(key=len)
    return pool[0]


async def _lookup_danbooru_cjk(raw_tag: str, cfg: AppConfig) -> tuple[str, str]:
    """Resolve Danbooru tag to (char_cjk, series_jp) via static fallback + live Danbooru wiki."""
    char_local, series_jp, _ = parse_danbooru_character_tag(raw_tag)
    if CJK_OR_KANA_RE.search(char_local):
        return char_local, series_jp

    if raw_tag in _WIKI_CACHE:
        cached_c, cached_s = _WIKI_CACHE[raw_tag]
        return cached_c or char_local, series_jp or cached_s

    try:
        async with httpx.AsyncClient(proxy=cfg.resolve_proxy(), timeout=4.0, follow_redirects=True) as client:
            resp = await client.get(
                "https://danbooru.donmai.us/wiki_pages.json",
                params={"search[title]": raw_tag},
                headers={"User-Agent": "JM-Lens/3.2"},
            )
            if resp.status_code == 200:
                items = resp.json()
                picked = ""
                if isinstance(items, list) and items:
                    other = items[0].get("other_names") or []
                    picked = _pick_cjk_name_from_wiki(list(other))
                # Cache confirmed wiki lookup result only on HTTP 200 (never poison cache on network errors)
                _WIKI_CACHE[raw_tag] = (picked, series_jp)
                if picked:
                    return picked, series_jp
    except Exception:
        pass

    return char_local, series_jp


def _infer_wd14_sync(image_bytes: bytes) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    img = load_image_from_bytes(image_bytes)
    inp = preprocess_wd14_image(img)
    session, tags = _load_wd14_runtime()
    input_name = session.get_inputs()[0].name
    probs = session.run(None, {input_name: inp})[0][0]

    char_hits: list[tuple[str, float]] = []
    gen_hits: list[tuple[str, float]] = []
    for idx, (name, cat) in enumerate(tags):
        if idx >= len(probs):
            break
        p = float(probs[idx])
        if cat == "4" and p >= 0.35:
            char_hits.append((name, p))
        elif cat == "0" and p >= 0.45:
            gen_hits.append((name, p))

    char_hits.sort(key=lambda x: -x[1])
    gen_hits.sort(key=lambda x: -x[1])
    return char_hits[:4], gen_hits[:14]


async def search_wd14(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Run local WD14 ONNX tagger to recover anime character, series, and fallback JM tags."""
    start = time.perf_counter()
    if not get_wd14_status()["installed"]:
        return EngineResult(
            engine="wd14",
            status="skipped",
            elapsed_ms=0,
            hint="未下载本地 WD14 角色模型（可在设置中一键下载 ~361MB）",
        )

    try:
        char_preds, gen_preds = await asyncio.wait_for(
            asyncio.to_thread(_infer_wd14_sync, image_bytes),
            timeout=20.0,
        )
        gen_tags = [name for name, _ in gen_preds]
        cn_fallback_tags: list[str] = []
        for gname in gen_tags:
            cn_t = DANBOORU_GENERAL_TAG_CN.get(gname)
            if cn_t and cn_t not in cn_fallback_tags:
                cn_fallback_tags.append(cn_t)
            if len(cn_fallback_tags) >= 4:
                break

        visible_gen_tags = [g for g in gen_tags if g not in SKIP_GENERAL_TAGS][:8]
        hits: list[UpstreamHit] = []

        if char_preds:
            resolved = await asyncio.gather(*[_lookup_danbooru_cjk(name, cfg) for name, _ in char_preds[:3]])
            seen_queries: set[str] = set()
            for (raw_tag, prob), (char_name, series_jp) in zip(char_preds[:3], resolved):
                _, _, series_cn = parse_danbooru_character_tag(raw_tag)
                active_series = series_jp or series_cn
                combo = f"{active_series} {char_name}".strip() if (active_series and char_name) else char_name
                if not combo or combo.casefold() in seen_queries:
                    continue
                seen_queries.add(combo.casefold())
                hits.append(
                    UpstreamHit(
                        engine="wd14",
                        title=combo,
                        characters=char_name,
                        material=series_jp or series_cn,
                        similarity=round(prob * 100.0, 1),
                        source_site="WD14 本地角色识别",
                        tags=visible_gen_tags,
                        extra={
                            "raw_tag": raw_tag,
                            "series_cn": series_cn,
                            "fallback_jm_tags": cn_fallback_tags,
                        },
                    )
                )

        if not hits and cn_fallback_tags:
            hits.append(
                UpstreamHit(
                    engine="wd14",
                    title=" ".join(cn_fallback_tags),
                    similarity=60.0,
                    source_site="WD14 特征标签推测",
                    tags=visible_gen_tags,
                    extra={
                        "tags_only": True,
                        "fallback_jm_tags": cn_fallback_tags,
                    },
                )
            )

        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="wd14",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="wd14",
            status="error",
            elapsed_ms=elapsed,
            error_message=f"WD14 推理失败: {str(exc)[:120]}",
        )
