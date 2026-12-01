"""End-to-end 15-case benchmark runner & Before/After comparator for JM Lens."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

_REPO_GUESS = Path(__file__).resolve().parent.parent
REPO_ROOT = Path(os.environ.get("JM_REPO_ROOT") or _REPO_GUESS)
sys.path.insert(0, str(REPO_ROOT))

import app.engines.wd_tagger as wd_tagger
from app.config import AppConfig, ConfigManager
from app.jm.matcher import _authors_compatible, normalize_work_group_key
from app.server import create_app
from app.storage import StorageManager

BENCH_DIR = Path(__file__).resolve().parent
MANIFEST_PATH = BENCH_DIR / "manifest_v2.json"
READONLY_WD14_DIR = Path(os.environ.get("JM_WD14_DIR") or (REPO_ROOT / "data" / "models" / "wd-vit-tagger-v3"))


def _parse_sse_complete(sse_text: str) -> tuple[dict[str, Any] | None, str, list[str]]:
    """Parse complete payload (or error message) from SSE stream text."""
    cur_event = ""
    complete_payload: dict[str, Any] | None = None
    last_jm: dict[str, Any] | None = None
    err_msg = ""
    executed_queries: list[str] = []
    for raw_line in sse_text.splitlines():
        line = raw_line.strip()
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_str = line.split(":", 1)[1].strip()
            try:
                obj = json.loads(data_str)
            except Exception:
                continue
            if cur_event == "complete":
                complete_payload = obj
            elif cur_event == "clues_ready":
                aq = obj.get("auto_queries") or []
                if aq:
                    executed_queries = [str(c.get("query") or "") for c in aq if c.get("query")]
            elif cur_event == "jm_done":
                last_jm = obj
            elif cur_event == "error":
                err_msg = str(obj.get("message") or "unknown error")
    if complete_payload is None and last_jm is not None:
        complete_payload = {"jm_candidates": last_jm.get("candidates") or []}
    return complete_payload, err_msg, executed_queries


def _cand_matches_exact(cand: dict[str, Any], target_aid: str) -> bool:
    if str(cand.get("album_id") or "") == target_aid:
        return True
    for alt in cand.get("alt_versions") or []:
        if str(alt.get("album_id") or "") == target_aid:
            return True
    return False


def _cand_matches_work(cand: dict[str, Any], target_wkey: str, target_author: str) -> bool:
    titles_to_check = [(cand.get("title") or "", cand.get("author") or "")]
    for alt in cand.get("alt_versions") or []:
        titles_to_check.append((alt.get("title") or "", alt.get("author") or ""))
    for t, a in titles_to_check:
        wk = normalize_work_group_key(t)
        if not wk or not target_wkey:
            continue
        if (
            wk == target_wkey
            or (min(len(wk), len(target_wkey)) >= 5 and (wk in target_wkey or target_wkey in wk))
        ) and _authors_compatible(a, t, target_author, t):
            return True
    return False


def _classify_failure(
    exact_rank: int | None,
    work_rank: int | None,
    verified_hit: bool,
    engine_results: list[dict[str, Any]],
    auto_queries: list[dict[str, Any]],
    jm_candidates: list[dict[str, Any]],
) -> str:
    if exact_rank == 1:
        return "OK_EXACT"
    if work_rank == 1:
        return "OK_SAME_WORK"
    ok_hits = sum(
        len(er.get("hits") or [])
        for er in engine_results
        if er.get("status") == "ok" and er.get("engine") != "wd14"
    )
    if ok_hits == 0:
        return "FAIL_UPSTREAM_EMPTY"
    if not auto_queries:
        return "FAIL_CLUE_DRIFT"
    if not jm_candidates:
        return "FAIL_JM_RECALL"
    if exact_rank is not None or work_rank is not None:
        return "FAIL_RANKING" if not verified_hit else "OK_SAME_WORK"
    return "FAIL_JM_RECALL"


def run_suite(
    tag: str,
    *,
    case_filter: set[str] | None = None,
    mode: str = "deep",
    proxy: str = "http://127.0.0.1:7897",
    keep_runtime: bool = False,
    manifest_path: Path = MANIFEST_PATH,
) -> dict[str, Any]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))
    if case_filter:
        cases = [c for c in cases if c["case_id"] in case_filter]
        if not cases:
            raise ValueError(f"No cases matched filter: {sorted(case_filter)}")

    orig_get_wd14 = wd_tagger.get_wd14_dir
    if (READONLY_WD14_DIR / "model.onnx").is_file() and (READONLY_WD14_DIR / "selected_tags.csv").is_file():
        wd_tagger.get_wd14_dir = lambda: READONLY_WD14_DIR  # type: ignore[assignment]
        print(f"WD14 mounted read-only: {READONLY_WD14_DIR}")

    runtime_dir = BENCH_DIR / f"runtime_{tag}"
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir, ignore_errors=True)
    thumbs_dir = runtime_dir / "thumbs"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    cfg_mgr = ConfigManager(config_path=runtime_dir / "config.json")
    # VLM credentials come from the environment, never from the app's config.json,
    # so the benchmark stays isolated from the user's real profile.
    cfg = AppConfig(
        proxy_mode="custom" if proxy else "none",
        custom_proxy=proxy,
        search_mode=mode,
        enable_page_verify=True,
        page_verify_top_n=6,
        page_verify_budget_sec=100,
        request_timeout=22,
        vlm_provider=os.environ.get("JM_VLM_PROVIDER", "openai"),
        vlm_base_url=os.environ.get("JM_VLM_BASE_URL", ""),
        vlm_api_key=os.environ.get("JM_VLM_API_KEY", ""),
        vlm_model=os.environ.get("JM_VLM_MODEL", ""),
        vlm_fallback_model=os.environ.get("JM_VLM_FALLBACK_MODEL", ""),
    )
    cfg_mgr.save(cfg)
    storage = StorageManager(db_path=runtime_dir / "jm_lens.db", thumbs_dir=thumbs_dir)

    app = create_app(
        config_manager=cfg_mgr,
        storage=storage,
        thumbs_dir=thumbs_dir,
        web_dir=REPO_ROOT / "web",
    )
    results: list[dict[str, Any]] = []
    try:
        with TestClient(app) as client:
            for case in cases:
                cid = case["case_id"]
                rel_img = case.get("image_file")
                img_path = (BENCH_DIR / rel_img) if rel_img else Path(case["image_path"])
                img_bytes = img_path.read_bytes()
                t0 = time.monotonic()

                post_r = client.post(
                    "/api/search",
                    files={"file": (f"{cid}.jpg", img_bytes, "image/jpeg")},
                    data={"auto_trim": "true", "search_mode": mode, "source_label": case["scenario"]},
                )
                post_r.raise_for_status()
                job_id = post_r.json()["job_id"]
                sse_lines: list[str] = []
                with client.stream("GET", f"/api/search/stream/{job_id}", timeout=180.0) as sse_r:
                    for line in sse_r.iter_lines():
                        sse_lines.append(line)
                sse_text = "\n".join(sse_lines)
                elapsed = round(time.monotonic() - t0, 2)

                payload, err_msg, executed_queries = _parse_sse_complete(sse_text)
                payload = payload or {}
                engine_results = payload.get("engine_results") or []
                clues = payload.get("clues") or []
                jm_candidates = payload.get("jm_candidates") or []

                target_aid = str(case["album_id"])
                target_wkey = str(case["work_key"])
                target_author = str(case["author"])

                exact_rank: int | None = None
                work_rank: int | None = None
                verified_hit = False
                verified_page: int | None = None

                for idx, cand in enumerate(jm_candidates, start=1):
                    if exact_rank is None and _cand_matches_exact(cand, target_aid):
                        exact_rank = idx
                    if work_rank is None and _cand_matches_work(cand, target_wkey, target_author):
                        work_rank = idx
                    pm = cand.get("page_match") or {}
                    if pm.get("verified") and (
                        _cand_matches_exact(cand, target_aid)
                        or _cand_matches_work(cand, target_wkey, target_author)
                    ):
                        verified_hit = True
                        verified_page = pm.get("page_index")

                eng_summary: dict[str, str] = {}
                failed_engines: list[str] = []
                for er in engine_results:
                    en = str(er.get("engine") or "")
                    st = str(er.get("status") or "")
                    cnt = len(er.get("hits") or [])
                    ms = int(er.get("elapsed_ms") or 0)
                    eng_summary[en] = f"{st}({cnt},{ms}ms)"
                    if st == "error":
                        failed_engines.append(f"{en}: {er.get('error_message', '')[:45]}")

                top_cands_brief = [
                    {
                        "album_id": c.get("album_id"),
                        "score": c.get("score"),
                        "title": str(c.get("title") or "")[:55],
                        "author": c.get("author"),
                        "verified": bool((c.get("page_match") or {}).get("verified")),
                        "page_index": (c.get("page_match") or {}).get("page_index"),
                        "reasons": c.get("match_reasons") or [],
                        "alt_ids": [a.get("album_id") for a in (c.get("alt_versions") or [])],
                    }
                    for c in jm_candidates[:45]
                ]

                attr = _classify_failure(
                    exact_rank, work_rank, verified_hit, engine_results, clues[:8], jm_candidates
                )

                rec = {
                    "case_id": cid,
                    "scenario": case["scenario"],
                    "difficulty": case.get("difficulty", "medium"),
                    "target_album_id": target_aid,
                    "target_author": target_author,
                    "target_title": case["title"],
                    "target_page_index": case["page_index"],
                    "target_total_pages": case["total_pages"],
                    "exact_rank": exact_rank,
                    "work_rank": work_rank,
                    "exact_top1": exact_rank == 1,
                    "exact_top3": exact_rank is not None and exact_rank <= 3,
                    "work_top1": work_rank == 1,
                    "work_top3": work_rank is not None and work_rank <= 3,
                    "verified_hit": verified_hit,
                    "verified_page": verified_page,
                    "elapsed_sec": elapsed,
                    "attribution": attr,
                    "error": err_msg,
                    "engine_summary": eng_summary,
                    "failed_engines": failed_engines,
                    "auto_queries": executed_queries,
                    "top_clues": [
                        {
                            "q": c.get("query"),
                            "k": c.get("kind"),
                            "w": c.get("weight"),
                            "e": c.get("source_engine"),
                            "es": c.get("source_engines") or [],
                        }
                        for c in clues[:12]
                    ],
                    "top_candidates": top_cands_brief,
                }
                results.append(rec)
                print(
                    f"[{cid}] {case['scenario']:20s} | {attr:18s} | exact_r={str(exact_rank):>4s} "
                    f"work_r={str(work_rank):>4s} | ver={str(verified_hit):5s}(p{verified_page}) | {elapsed:5.1f}s",
                    flush=True,
                )
                if attr not in ("OK_EXACT", "OK_SAME_WORK"):
                    print(f"     clues={[(c['q'][:22], c['e'], c['w']) for c in rec['top_clues'][:5]]}", flush=True)
                    print(
                        f"     top_cands={[(tc['album_id'], tc['score'], tc['title'][:28]) for tc in top_cands_brief[:3]]}",
                        flush=True,
                    )
                    if failed_engines:
                        print(f"     errors={failed_engines[:4]}", flush=True)
    finally:
        wd_tagger.get_wd14_dir = orig_get_wd14
        try:
            storage.close()
        except Exception:
            pass
        if not keep_runtime:
            shutil.rmtree(runtime_dir, ignore_errors=True)

    latencies = [r["elapsed_sec"] for r in results] or [0.0]
    summary = {
        "tag": tag,
        "mode": mode,
        "total": len(results),
        "exact_top1": sum(1 for r in results if r["exact_top1"]),
        "exact_top3": sum(1 for r in results if r["exact_top3"]),
        "work_top1": sum(1 for r in results if r["work_top1"]),
        "work_top3": sum(1 for r in results if r["work_top3"]),
        "verified_hits": sum(1 for r in results if r["verified_hit"]),
        "avg_elapsed_sec": round(sum(latencies) / len(latencies), 2),
        "p50_elapsed_sec": round(statistics.median(latencies), 2),
        "max_elapsed_sec": round(max(latencies), 2),
        "attribution_counts": dict(Counter(r["attribution"] for r in results)),
    }
    report = {"summary": summary, "cases": results}
    out_path = BENCH_DIR / f"{tag}_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Saved report -> {out_path}")
    return report


def compare_reports(base_tag: str, after_tag: str) -> None:
    base_path = BENCH_DIR / f"{base_tag}_report.json"
    after_path = BENCH_DIR / f"{after_tag}_report.json"
    base = json.loads(base_path.read_text(encoding="utf-8"))
    after = json.loads(after_path.read_text(encoding="utf-8"))
    print(f"\n=== SUMMARY COMPARISON ({base_tag} -> {after_tag}) ===")
    print(f"{base_tag:10s}:", json.dumps(base["summary"], ensure_ascii=False))
    print(f"{after_tag:10s}:", json.dumps(after["summary"], ensure_ascii=False))
    after_map = {c["case_id"]: c for c in after["cases"]}
    print("\nCase-by-case:")
    regressions: list[str] = []
    for b in base["cases"]:
        cid = b["case_id"]
        a = after_map.get(cid)
        if not a:
            continue
        b_ok = b["work_top1"] or b["exact_top1"]
        a_ok = a["work_top1"] or a["exact_top1"]
        flag = " [REGRESSION]" if (b_ok and not a_ok) else (" [IMPROVED]" if (not b_ok and a_ok) else "")
        if b_ok and not a_ok:
            regressions.append(cid)
        print(
            f"{cid} {b['scenario']:20s} | "
            f"{base_tag}: {b['attribution']:18s} (ex={b['exact_rank']}, wk={b['work_rank']}, ver={b['verified_hit']}, {b['elapsed_sec']}s) -> "
            f"{after_tag}: {a['attribution']:18s} (ex={a['exact_rank']}, wk={a['work_rank']}, ver={a['verified_hit']}, {a['elapsed_sec']}s){flag}"
        )
    if regressions:
        print(f"\nWARNING: Regressions detected in: {regressions}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run or compare JM Lens 15-case real-world benchmark.")
    parser.add_argument("--tag", default="baseline", help="Report tag name (saves <tag>_report.json)")
    parser.add_argument("--cases", default="", help="Comma-separated case IDs, e.g. Q01,Q10")
    parser.add_argument("--mode", default="deep", choices=["deep", "fast"], help="Search mode")
    parser.add_argument("--proxy", default="http://127.0.0.1:7897", help="HTTP proxy URL (empty for none)")
    parser.add_argument("--keep-runtime", action="store_true", help="Keep runtime_<tag> DB and thumbs after run")
    parser.add_argument("--manifest", default=str(MANIFEST_PATH), help="Path to a case manifest (default: manifest.json)")
    parser.add_argument("--compare", nargs=2, metavar=("BASE_TAG", "AFTER_TAG"), help="Compare two saved reports")
    args = parser.parse_args()

    if args.compare:
        compare_reports(args.compare[0], args.compare[1])
    else:
        case_filter = {c.strip() for c in args.cases.split(",") if c.strip()} or None
        run_suite(
            args.tag,
            case_filter=case_filter,
            mode=args.mode,
            proxy=args.proxy,
            keep_runtime=args.keep_runtime,
            manifest_path=Path(args.manifest),
        )


if __name__ == "__main__":
    main()
