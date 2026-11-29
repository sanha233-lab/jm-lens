"""Behaviour locks driven by captured upstream fixtures.

These run against a frozen snapshot of real engine responses
(tests/fixtures/upstream/), so clue-prioritisation changes can be judged in
seconds instead of a 17-minute end-to-end run.
"""

import json
from pathlib import Path

import pytest

from app.engines.models import UpstreamHit
from app.jm.clue_extractor import extract_clues_from_hits

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "upstream"


def _load_hits(case_id: str) -> list[UpstreamHit]:
    doc = json.loads((FIXTURE_DIR / f"{case_id}.json").read_text(encoding="utf-8"))
    hits: list[UpstreamHit] = []
    for result in doc["engine_results"]:
        if result.get("status") != "ok":
            continue
        hits.extend(UpstreamHit(**h) for h in result["hits"])
    return hits


def _query_blob(case_id: str) -> str:
    auto_queries, _ = extract_clues_from_hits(_load_hits(case_id), max_auto_queries=6)
    return " ".join(c.query for c in auto_queries)


# Cases that already resolve. Their ground-truth author must keep holding a query
# slot; losing one is a regression. This is exactly how the engine-round-robin
# experiment broke Q02, and it would have been caught here in seconds.
RESOLVED_CASES = {
    "Q02": "八尋ぽち",
    "Q03": "みさおか",
    "Q05": "ちこせわと",
    "Q06": "えれ2エアロ",
    "Q12": "森野",
    "Q14": "武田弘光",
}


@pytest.mark.parametrize("case_id,author", sorted(RESOLVED_CASES.items()))
def test_resolved_case_keeps_ground_truth_author(case_id: str, author: str):
    assert author in _query_blob(case_id), f"{case_id}: 真值作者 {author} 被挤出查询席位"


# Upstream did return the right title for these cases, but the scoring stack still
# buries it under same-series cross-site noise. strict=True means a future fix
# turns these green and fails the suite until the marker is removed.
PENDING_CASES: dict[str, str] = {}


# The clue layer is already fixed for these: the upstream title now reaches a
# query slot. They still fail end-to-end, so the remaining blocker sits further
# downstream (JM recall / candidate ranking), not here.
CLUE_LAYER_FIXED_CASES = {
    "Q01": "でもんじゃ",
    "Q04": "VictimGirls",
    "Q09": "ボーイッシュ彼女",
    "Q15": "北海道の猟師",
}


@pytest.mark.parametrize("case_id,needle", sorted(CLUE_LAYER_FIXED_CASES.items()))
def test_upstream_correct_title_reaches_query_slots_downstream_blocked(case_id: str, needle: str):
    assert needle in _query_blob(case_id), f"{case_id}: 线索层回归，正确标题再次被挤出"


@pytest.mark.skipif(not PENDING_CASES, reason="all clue-layer cases fixed")
@pytest.mark.xfail(strict=True, reason="评分体系待重构：正确线索被同源跨站噪音压制")
@pytest.mark.parametrize("case_id,needle", sorted(PENDING_CASES.items()))
def test_upstream_correct_title_reaches_query_slots(case_id: str, needle: str):
    assert needle in _query_blob(case_id), f"{case_id}: 上游已有的正确标题未进入查询席位"
