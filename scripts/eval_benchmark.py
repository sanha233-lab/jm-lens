"""Evaluate JM Lens accuracy and latency against a benchmark directory (containing images and answers.xlsx)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import AppConfig, ConfigManager
from app.engines.models import EngineResult, UpstreamHit
from app.engines.orchestrator import (
    ENGINE_ORDER,
    WAVE1_ENGINES,
    merge_engine_results,
    run_deep_expansion,
    run_upstream_engines,
)
from app.engines.vlm import synthesize_clues_with_vlm
from app.image_utils import (
    auto_trim_borders,
    compute_visual_signature,
    load_image_from_bytes,
    prepare_search_image,
)
from app.jm.client import JmClientWrapper
from app.jm.clue_extractor import extract_clues_from_engine_results
from app.jm.matcher import group_candidate_versions, match_clues_to_jm
from app.jm.metadata_bridge import resolve_cross_site_metadata
from app.jm.page_verifier import verify_candidates_pages
from app.paths import get_thumbs_dir


def load_answers_xlsx(xlsx_path: Path) -> dict[str, str]:
    """Read (image_stem -> expected_jm_id) pairs from an Excel workbook (.xlsx) using stdlib."""
    with zipfile.ZipFile(xlsx_path) as zf:
        ss: list[str] = []
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ss = ["".join(t.text or "" for t in si.findall(".//m:t", ns)) for si in root.findall("m:si", ns)]
        sheet = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        mapping: dict[str, str] = {}
        for row in sheet.findall(".//m:row", ns):
            vals: list[str] = []
            for cell in row.findall("m:c", ns):
                ctype = cell.attrib.get("t")
                vnode = cell.find("m:v", ns)
                if vnode is None or vnode.text is None:
                    vals.append("")
                elif ctype == "s":
                    vals.append(ss[int(vnode.text)])
                else:
                    vals.append(vnode.text)
            if len(vals) >= 2 and vals[1].strip().isdigit():
                label = vals[0].strip()
                digits = "".join(ch for ch in label if ch.isdigit()) or label
                mapping[digits] = vals[1].strip()
    return mapping


def _find_bench_images(bench_dir: Path, ans_map: dict[str, str], only: set[str] | None) -> list[tuple[Path, str]]:
    items: list[tuple[Path, str]] = []
    for path in sorted(bench_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        if only and path.name.lower() not in only and path.stem.lower() not in only:
            continue
        expected = ans_map.get(path.stem) or ans_map.get("".join(ch for ch in path.stem if ch.isdigit()))
        if expected:
            items.append((path, expected))
    return items


async def eval_one_image(
    img_path: Path,
    expected_id: str,
    cfg: AppConfig,
    jm: JmClientWrapper,
    mode: str,
    run_verify: bool = False,
) -> dict[str, object]:
    t0 = time.perf_counter()
    raw = img_path.read_bytes()
    img = load_image_from_bytes(raw)
    trimmed, box = auto_trim_borders(img)
    search_bytes = prepare_search_image(trimmed)
    ocr_bytes = prepare_search_image(trimmed, max_side=2800, quality=92)
    sig = compute_visual_signature(trimmed)

    w1_subset = ENGINE_ORDER if mode == "fast" else WAVE1_ENGINES
    w1_res = await run_upstream_engines(
        search_bytes,
        cfg,
        ocr_image_bytes=ocr_bytes,
        engine_subset=w1_subset,
    )
    w1_hits = [h for r in w1_res if r.status == "ok" for h in r.hits]
    w1_bridge = await resolve_cross_site_metadata(w1_hits, cfg)
    merged = (
        merge_engine_results(w1_res, [EngineResult(engine="ehentai", status="ok", hits=w1_bridge)])
        if w1_bridge
        else w1_res
    )

    aq1, ac1 = extract_clues_from_engine_results(merged, max_auto_queries=6)
    has_wm = any((h.extra or {}).get("has_ai_watermark") for r in merged for h in r.hits)
    vlm_tags1: list[str] = [
        str(t)
        for r in merged
        for h in r.hits
        for t in ((h.extra or {}).get("fallback_jm_tags") or [])
        if str(t).strip()
    ]
    w1_all_hits = [h for r in merged if r.status == "ok" for h in r.hits]
    cands1 = await match_clues_to_jm(
        aq1,
        ac1,
        w1_all_hits,
        jm,
        cfg,
        query_image_sig=sig,
        expand_authors=True,
        fallback_tag_queries=vlm_tags1 if mode == "fast" else None,
    ) if aq1 else []
    w1_rank = next((i + 1 for i, c in enumerate(cands1) if c.album_id == expected_id), None)
    w1_score = next((c.score for c in cands1 if c.album_id == expected_id), None)

    final_cands = cands1
    final_aq = aq1
    final_res = merged

    if mode == "deep":
        deep_res, (vlm_synth, vlm_tags2) = await asyncio.gather(
            run_deep_expansion(trimmed, cfg, dict(cfg.engines), has_ai_watermark=has_wm),
            synthesize_clues_with_vlm(search_bytes, w1_all_hits, cfg) if cfg.engines.get("vlm") else asyncio.sleep(0, result=([], [])),
        )
        w2_new_hits = [h for r in deep_res if r.status == "ok" for h in r.hits]
        w2_bridge = await resolve_cross_site_metadata(w2_new_hits, cfg)
        extra = list(deep_res)
        if vlm_synth:
            extra.append(EngineResult(engine="vlm", status="ok", hits=vlm_synth))
        if w2_bridge:
            extra.append(EngineResult(engine="ehentai", status="ok", hits=w2_bridge))
        final_res = merge_engine_results(merged, extra)
        final_aq, final_ac = extract_clues_from_engine_results(final_res, max_auto_queries=10)
        final_hits = [h for r in final_res if r.status == "ok" for h in r.hits]
        fb_tags = list(dict.fromkeys([*vlm_tags1, *vlm_tags2]))[:3]
        if final_aq or fb_tags:
            final_cands = await match_clues_to_jm(
                final_aq,
                final_ac,
                final_hits,
                jm,
                cfg,
                query_image_sig=sig,
                expand_authors=True,
                fallback_tag_queries=fb_tags,
            )
            final_cands = group_candidate_versions(final_cands)

    if run_verify and final_cands:
        ocr_lines = [c.query for c in final_aq if c.source_engine == "ocr" and len(c.query) >= 4]
        final_cands = await verify_candidates_pages(
            candidates=final_cands,
            query_img=trimmed,
            query_ocr_lines=ocr_lines,
            jm_client=jm,
            cfg=cfg,
            thumbs_dir=get_thumbs_dir(),
            job_id=f"bench_{img_path.stem}",
        )
        final_cands = group_candidate_versions(final_cands)

    def _find_cand(cands_list: list, target_id: str) -> tuple[int | None, object | None]:
        for idx, c in enumerate(cands_list):
            if c.album_id == target_id or any(alt.album_id == target_id for alt in c.alt_versions):
                return idx + 1, c
        return None, None

    f_rank, f_cand = _find_cand(final_cands, expected_id)
    f_score = f_cand.score if f_cand else None
    f_pm = f_cand.page_match if f_cand else None
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    verify_txt = (
        f"verified={f_pm.verified}({f_pm.method}:p{f_pm.page_index})" if f_pm else "verified=False"
    )
    print(
        f"[{img_path.name}] target=JM{expected_id} trim={box['trimmed']} sz={trimmed.size} "
        f"| Wave1: rank={w1_rank} score={w1_score} | Final: rank={f_rank} score={f_score} {verify_txt} | {elapsed_ms}ms",
        flush=True,
    )
    print(
        "  Engines:",
        {r.engine: f"{r.status}({len(r.hits)})" for r in final_res if r.status != "skipped"},
        flush=True,
    )
    print("  Final auto_queries:", [(c.query, c.source_engine, c.weight) for c in final_aq], flush=True)
    print(
        "  Top3:",
        [
            (
                c.album_id,
                c.score,
                c.title[:34],
                f"alts={len(c.alt_versions)}",
                c.page_match.page_index if (c.page_match and c.page_match.verified) else None,
            )
            for c in final_cands[:3]
        ],
        flush=True,
    )

    return {
        "file": img_path.name,
        "expected": expected_id,
        "w1_rank": w1_rank,
        "final_rank": f_rank,
        "elapsed_ms": elapsed_ms,
    }


async def main_async(args: argparse.Namespace) -> int:
    bench_dir = Path(args.dir)
    xlsx_path = bench_dir / "答案.xlsx"
    ans_map = load_answers_xlsx(xlsx_path)
    only = {s.lower() for s in args.only} if args.only else None
    cases = _find_bench_images(bench_dir, ans_map, only)
    if not cases:
        print("No matching benchmark images found.", file=sys.stderr)
        return 1

    cfg = ConfigManager().load()
    if args.timeout:
        cfg.request_timeout = args.timeout
    jm = JmClientWrapper()

    results = []
    for img_path, expected in cases:
        results.append(await eval_one_image(img_path, expected, cfg, jm, args.mode, run_verify=args.verify))

    total = len(results)
    hit1 = sum(1 for r in results if r["final_rank"] == 1)
    hit5 = sum(1 for r in results if r["final_rank"] is not None and int(r["final_rank"]) <= 5)
    hit18 = sum(1 for r in results if r["final_rank"] is not None)
    print("\n=== BENCHMARK SUMMARY ===", flush=True)
    print(f"Total: {total} | Hit@1: {hit1}/{total} | Hit@5: {hit5}/{total} | Hit@18: {hit18}/{total}", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate JM Lens recall & ranking on a benchmark dataset")
    parser.add_argument("--dir", default="benchmark", help="Benchmark folder containing images and 答案.xlsx")
    parser.add_argument("--mode", choices=("deep", "fast"), default="deep")
    parser.add_argument("--timeout", type=int, default=18)
    parser.add_argument("--verify", action="store_true", help="Run Wave-3 inner-page verification & version grouping")
    parser.add_argument("--only", nargs="*", help="Filter image names or stems")
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
