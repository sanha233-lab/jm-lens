"""Capture real JMComic search results for the 15 upstream cases into offline fixtures.

Query strings are resolved exactly the way app.jm.matcher._run_query_text does it
(AND-form -> CJK-only form -> tail token -> raw query), so replaying the fixture
reproduces the same rows the live matcher would have received.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
UPSTREAM = REPO / "tests" / "fixtures" / "upstream"
OUT = REPO / "tests" / "fixtures" / "jm"
sys.path.insert(0, str(REPO))

from app.config import AppConfig
from app.engines.models import UpstreamHit
from app.jm.client import JmClientWrapper
from app.jm.clue_extractor import CJK_RE, JAPANESE_KANA_RE, extract_clues_from_hits, normalize_unicode
from app.jm.matcher import _format_jm_and_query

PROXY = os.environ.get("JM_CAPTURE_PROXY", "http://127.0.0.1:7897")
MAX_QUERIES = 6
CONCURRENCY = 3
KEEP = ("album_id", "title", "author", "tags", "page_count", "category")


def _key(query: str) -> str:
    return normalize_unicode(query).casefold()


def _slim(row: dict) -> dict:
    out: dict = {"album_id": str(row.get("album_id") or "")}
    for field in KEEP[1:]:
        val = row.get(field)
        if val in (None, "", []):
            continue
        out[field] = val
    return out


def _load_hits(case_id: str) -> list[UpstreamHit]:
    doc = json.loads((UPSTREAM / f"{case_id}.json").read_text(encoding="utf-8"))
    hits: list[UpstreamHit] = []
    for result in doc["engine_results"]:
        if result.get("status") != "ok":
            continue
        hits.extend(UpstreamHit(**h) for h in result["hits"])
    return hits


async def _search(client: JmClientWrapper, cfg: AppConfig, query: str, state: dict) -> list[dict]:
    key = _key(query)
    if key in state["rows"]:
        return state["rows"][key]
    if key in state["failed"]:
        return []
    async with state["sem"]:
        last: Exception | None = None
        for _attempt in range(2):
            try:
                rows = await client.search(query, cfg, page=1)
            except Exception as exc:  # timeout / 403 / network
                last = exc
                await asyncio.sleep(0.4)
                continue
            state["rows"][key] = rows
            return rows
        state["failed"][key] = f"{type(last).__name__}: {str(last)[:180]}"
        print(f"    ! {query!r} -> {state['failed'][key]}", flush=True)
        return []


async def _resolve(client: JmClientWrapper, cfg: AppConfig, query_text: str, state: dict) -> list[str]:
    """Mirror matcher._run_query_text: return every query string actually issued."""
    issued: list[str] = []
    norm_q = normalize_unicode(query_text).strip()
    and_q = _format_jm_and_query(norm_q)
    if and_q != norm_q:
        issued.append(and_q)
        if await _search(client, cfg, and_q, state):
            return issued
        toks = [t for t in norm_q.split(" ") if t]
        cjk_toks = [t for t in toks if len(t) >= 2 and (CJK_RE.search(t) or JAPANESE_KANA_RE.search(t))]
        if cjk_toks and len(cjk_toks) < len(toks):
            cjk_fb = " ".join(f"+{t}" for t in cjk_toks) if len(cjk_toks) >= 2 else cjk_toks[0]
            issued.append(cjk_fb)
            if await _search(client, cfg, cjk_fb, state):
                return issued
        if len(toks) == 2 and len(toks[1]) >= 2 and (CJK_RE.search(toks[1]) or JAPANESE_KANA_RE.search(toks[1])):
            issued.append(toks[1])
            if await _search(client, cfg, toks[1], state):
                return issued
    issued.append(norm_q)
    await _search(client, cfg, norm_q, state)
    return issued


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        proxy_mode="custom",
        custom_proxy=PROXY,
        request_timeout=25,
        search_mode="fast",
        enable_page_verify=False,
    )
    client = JmClientWrapper()
    state = {"rows": {}, "failed": {}, "sem": asyncio.Semaphore(CONCURRENCY)}
    captured_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    total_bytes = 0
    for path in sorted(UPSTREAM.glob("*.json")):
        case_id = path.stem
        hits = _load_hits(case_id)
        auto_queries, _all_clues = extract_clues_from_hits(hits, max_auto_queries=MAX_QUERIES)
        print(f"[{case_id}] queries={len(auto_queries)}", flush=True)

        issued_lists = await asyncio.gather(
            *[_resolve(client, cfg, clue.query, state) for clue in auto_queries]
        )
        frozen: dict[str, dict] = {}
        errors: list[dict] = []
        for issued in issued_lists:
            for query in issued:
                key = _key(query)
                if key in state["rows"] and key not in frozen:
                    frozen[key] = {"query": query, "rows": [_slim(r) for r in state["rows"][key]]}
                if key in state["failed"] and not any(e["query"] == query for e in errors):
                    errors.append({"query": query, "error": state["failed"][key]})

        doc = {
            "case_id": case_id,
            "captured_at": captured_at,
            "queries": list(frozen.values()),
            "errors": errors,
        }
        dest = OUT / f"{case_id}.json"
        dest.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        size = dest.stat().st_size
        total_bytes += size
        hit_q = sum(1 for q in doc["queries"] if q["rows"])
        print(f"    -> {len(doc['queries'])} queries, {hit_q} with rows, errors={len(errors)}, {size/1024:.1f} KB", flush=True)

    files = sorted(OUT.glob("*.json"))
    print(f"\nfixtures={len(files)} total={total_bytes/1024:.1f} KB")
    for dest in files:
        doc = json.loads(dest.read_text(encoding="utf-8"))
        nrows = sum(len(q["rows"]) for q in doc["queries"])
        print(f"  {dest.name}: queries={len(doc['queries'])} rows={nrows} errors={len(doc['errors'])}")


asyncio.run(main())
