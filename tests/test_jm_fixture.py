"""Offline regression loop for the JM candidate-ranking layer.

Frozen JMComic search rows (tests/fixtures/jm/) are replayed into
match_clues_to_jm through a stub client, so a ranking change can be judged in
seconds instead of a 17-minute end-to-end run. The query strings were captured
in the same resolution order matcher._run_query_text uses, so replay hands the
matcher exactly the rows the live search would have returned.
"""

import asyncio
import json
from pathlib import Path

import pytest

from app.config import AppConfig
from app.engines.models import UpstreamHit
from app.jm.clue_extractor import extract_clues_from_hits, normalize_unicode
from app.jm.matcher import match_clues_to_jm

UPSTREAM_DIR = Path(__file__).parent / "fixtures" / "upstream"
JM_DIR = Path(__file__).parent / "fixtures" / "jm"
CASE_IDS = sorted(path.stem for path in JM_DIR.glob("*.json"))

CFG = AppConfig(proxy_mode="direct", jm_use_proxy=False, enable_page_verify=False)


class FrozenJmClient:
    """Offline stand-in for JmClientWrapper: replays the captured search rows."""

    def __init__(self, rows_by_query: dict[str, list[dict]]) -> None:
        self._rows = rows_by_query
        self.searched: list[str] = []

    async def search(self, query: str, cfg: AppConfig, page: int = 1) -> list[dict]:
        self.searched.append(query)
        key = normalize_unicode(query).casefold()
        return [dict(row) for row in self._rows.get(key, [])]

    async def get_album_detail(self, album_id: str, cfg: AppConfig) -> dict | None:
        # Detail enrichment is a network call; frozen rows already carry the
        # ranking-relevant fields, so nothing is added here.
        return None


def _frozen_rows(case_id: str) -> dict[str, list[dict]]:
    doc = json.loads((JM_DIR / f"{case_id}.json").read_text(encoding="utf-8"))
    return {
        normalize_unicode(entry["query"]).casefold(): list(entry.get("rows") or [])
        for entry in doc.get("queries") or []
    }


def _case_inputs(case_id: str) -> tuple[list[UpstreamHit], str]:
    doc = json.loads((UPSTREAM_DIR / f"{case_id}.json").read_text(encoding="utf-8"))
    hits: list[UpstreamHit] = []
    for result in doc["engine_results"]:
        if result.get("status") != "ok":
            continue
        hits.extend(UpstreamHit(**hit) for hit in result["hits"])
    return hits, str(doc["ground_truth"]["album_id"])


_RANKED: dict[str, list] = {}


def _ranked(case_id: str) -> list:
    if case_id not in _RANKED:
        hits, _ = _case_inputs(case_id)
        auto_queries, all_clues = extract_clues_from_hits(hits, max_auto_queries=6)
        client = FrozenJmClient(_frozen_rows(case_id))
        _RANKED[case_id] = asyncio.run(
            match_clues_to_jm(auto_queries, all_clues, hits, client, CFG)
        )
    return _RANKED[case_id]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_recall_produces_candidates(case_id: str):
    assert _ranked(case_id), f"{case_id}: 冻结搜索行没有产出任何候选"


# Recalled into the frozen rows but buried by the scoring stack, so this case is a
# known ranking miss rather than harness noise. strict=True means a future fix
# turns it green and fails the suite until the marker is removed.
GT_RANKING_MISSES: dict[str, str] = {
    # Empty: Q11 (truth 1227056, recalled but scored 17.6) cleared the cut once
    # max_candidates went from 18 to 30. Keep the mechanism so a future ranking
    # regression can be pinned the same way.
}


def _gt_params() -> list:
    return [
        pytest.param(case_id, marks=pytest.mark.xfail(strict=True, reason=GT_RANKING_MISSES[case_id]))
        if case_id in GT_RANKING_MISSES
        else case_id
        for case_id in CASE_IDS
    ]


@pytest.mark.parametrize("case_id", _gt_params())
def test_ground_truth_album_in_frozen_rows_survives_ranking(case_id: str):
    _, album_id = _case_inputs(case_id)
    recall_ids = {
        str(row.get("album_id") or "")
        for rows in _frozen_rows(case_id).values()
        for row in rows
    }
    if album_id not in recall_ids:
        pytest.skip(f"{case_id}: 真值 {album_id} 不在冻结 rows 中，召回不归排序层负责")
    candidate_ids = [cand.album_id for cand in _ranked(case_id)]
    assert album_id in candidate_ids, f"{case_id}: 真值 {album_id} 已召回却被排序丢弃"


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_candidates_sorted_by_score_desc(case_id: str):
    scores = [cand.score for cand in _ranked(case_id)]
    assert scores == sorted(scores, reverse=True), f"{case_id}: 候选未按 score 降序"
