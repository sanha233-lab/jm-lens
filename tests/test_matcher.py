"""Unit tests for JMComic candidate scoring and async matching."""

import asyncio

from app.config import AppConfig
from app.engines.models import ExtractedClue, JmCandidate, UpstreamHit
from app.jm.matcher import (
    _format_jm_and_query,
    group_candidate_versions,
    match_clues_to_jm,
    normalize_work_group_key,
    score_candidate,
)


def test_score_candidate_prefers_title_and_author_match():
    clues = [
        ExtractedClue(query="夏夜之梦", kind="title_cn", weight=1.3, source_engine="saucenao", label="核心书名"),
        ExtractedClue(query="山田太郎", kind="author", weight=0.95, source_engine="saucenao", label="画师"),
    ]
    hits = [
        UpstreamHit(engine="saucenao", title="夏夜之梦", author="山田太郎", similarity=92.0),
    ]

    strong = {
        "album_id": "422866",
        "title": "[山田太郎] 夏夜之夢 [漢化組]",
        "author": "山田太郎",
        "tags": ["全彩", "山田太郎"],
    }
    weak = {
        "album_id": "999111",
        "title": "完全无关的其他漫画",
        "author": "别人",
        "tags": [],
    }

    strong_score, strong_reasons = score_candidate(strong, clues, hits, ["夏夜之梦", "山田太郎"])
    weak_score, _ = score_candidate(weak, clues, hits, ["山田太郎"])

    assert strong_score > 80.0
    assert strong_score > weak_score
    assert any("书名" in r for r in strong_reasons)
    assert any("画师" in r for r in strong_reasons)


def test_match_clues_to_jm_dedup_enriches_and_sorts():
    class FakeJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            if "夏夜" in query:
                return [
                    {"album_id": "1001", "title": "[山田] 夏夜之夢", "author": "", "category": "同人", "tags": []},
                    {"album_id": "1002", "title": "夏夜的杂谈集", "author": "路人", "category": "同人", "tags": ["短篇"]},
                ]
            if "山田" in query:
                return [
                    {"album_id": "1001", "title": "[山田] 夏夜之夢", "author": "山田", "category": "同人", "tags": []},
                ]
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            if album_id == "1001":
                return {
                    "album_id": "1001",
                    "title": "[山田] 夏夜之夢",
                    "author": "山田",
                    "authors": ["山田"],
                    "category": "同人",
                    "tags": ["纯爱", "汉化"],
                    "page_count": 32,
                }
            return None

    clues = [
        ExtractedClue(query="夏夜之夢", kind="title", weight=1.3, source_engine="ehentai"),
        ExtractedClue(query="山田", kind="author", weight=0.9, source_engine="ehentai"),
    ]
    hits = [UpstreamHit(engine="ehentai", title="[山田] 夏夜之夢", author="山田")]
    cfg = AppConfig()

    candidates = asyncio.run(
        match_clues_to_jm(
            auto_queries=clues,
            all_clues=clues,
            hits=hits,
            jm_client=FakeJmClient(),  # type: ignore[arg-type]
            cfg=cfg,
            favorite_ids={"1001"},
        )
    )

    assert len(candidates) == 2
    assert candidates[0].album_id == "1001"
    assert candidates[0].is_favorite is True
    assert candidates[0].page_count == 32
    assert "纯爱" in candidates[0].tags
    assert len(candidates[0].matched_queries) == 2


def test_partial_overlap_penalty_and_noise_pruning():
    clues = [
        ExtractedClue(query="義妹の友達が抜いてくる", kind="title", weight=1.6, source_engine="yandex"),
        ExtractedClue(query="あんぼーる", kind="author", weight=1.5, source_engine="yandex"),
    ]
    hits = [UpstreamHit(engine="yandex", title="あんぼーる 義妹の友達が抜いてくる")]

    true_match = {
        "album_id": "1493182",
        "title": "[あんぼーる (あんぼーる)] 義妹の友達が抜いてくる [中國翻譯]",
        "author": "あんぼーる",
        "tags": ["全彩"],
    }
    false_overlap = {
        "album_id": "514604",
        "title": "[サンバルキン] 義妹が睡眠薬飲ませようとしてくるんですけど…",
        "author": "サンバルキン",
        "tags": [],
    }
    junk = {
        "album_id": "999999",
        "title": "全く関係のない別の作品名タイトルです",
        "author": "別人",
        "tags": [],
    }

    true_score, true_reasons = score_candidate(true_match, clues, hits, ["義妹の友達が抜いてくる", "あんぼーる"])
    false_score, false_reasons = score_candidate(false_overlap, clues, hits, ["義妹の友達が抜いてくる"])
    junk_score, _ = score_candidate(junk, clues, hits, ["義妹の友達が抜いてくる"])

    assert true_score >= 85.0
    assert "核心书名高度匹配" in true_reasons
    assert "画师/社团完全吻合" in true_reasons
    assert false_score < 70.0
    assert "核心书名高度匹配" not in false_reasons
    assert junk_score < 38.0

    class PruneJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            return [true_match, false_overlap, junk]

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return None

    cands = asyncio.run(
        match_clues_to_jm(
            auto_queries=clues,
            all_clues=clues,
            hits=hits,
            jm_client=PruneJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
        )
    )
    assert cands[0].album_id == "1493182"
    assert cands[0].score >= 85.0


def test_sc_tc_not_counted_as_two_queries_and_ocr_beats_yandex_noise():
    clues = [
        ExtractedClue(query="f-m-e-p (40082636) 轨迹系列 #29", kind="title", weight=0.77, source_engine="yandex"),
        ExtractedClue(query="f-m-e-p (40082636) 軌跡系列 #29", kind="title_tw", weight=0.747, source_engine="yandex"),
        ExtractedClue(query="神聖士狄安娜", kind="title", weight=0.95, source_engine="ocr"),
        ExtractedClue(query="狄安娜", kind="title", weight=0.95, source_engine="ocr"),
        ExtractedClue(query="神聖畸士", kind="title", weight=0.95, source_engine="ocr"),
    ]
    hits = [
        UpstreamHit(engine="yandex", title="Pixiv f-m-e-p (40082636) 轨迹系列 #29"),
        UpstreamHit(engine="ocr", title="不相关高分OCR干扰:", similarity=92.0),
    ]

    wrong_cand = {
        "album_id": "1468902",
        "title": "[Pixiv] f-m-e-p (40082636) 軌跡系列#41 女奴隸—分娩秀—",
        "author": "40082636",
        "tags": [],
    }
    right_cand = {
        "album_id": "1485154",
        "title": "神聖騎士狄安娜的贖罪 [い～どぅ～] 神聖騎士ディアンナの贖罪",
        "author": "い～どぅ～",
        "tags": ["巨乳"],
    }

    wrong_score, wrong_reasons = score_candidate(
        wrong_cand,
        clues,
        hits,
        ["f-m-e-p (40082636) 轨迹系列 #29", "f-m-e-p (40082636) 軌跡系列 #29"],
    )
    right_score, right_reasons = score_candidate(right_cand, clues, hits, ["狄安娜"])

    assert "2 路线索交叉命中" not in wrong_reasons
    assert wrong_score < 60.0
    assert right_score >= 80.0
    assert "多组画面文字交叉印证" in right_reasons
    assert right_score > wrong_score + 20.0


def test_author_catalog_expansion_and_fallback_tag_recall():
    class AuthorExpandJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            if "ワンショット" in query:
                return [
                    {
                        "album_id": "642677",
                        "title": "一發入魂屈服的幼犬 [メツブシ] ワンショットアンダーパピー",
                        "author": "メツブシ",
                        "category": "單行本",
                        "tags": [],
                    }
                ]
            if query == "メツブシ":
                return [
                    {
                        "album_id": "1090172",
                        "title": "[メツブシ] デコ×デコ【デジタル特裝版】",
                        "author": "メツブシ",
                        "category": "單行本",
                        "tags": ["雙馬尾"],
                    }
                ]
            if "女僕" in query:
                return [
                    {
                        "album_id": "1474680",
                        "title": "[Amiyako]偷啃被發現，隻好用特殊服務補償了QAQ [AI Generated]",
                        "author": "Amiyako",
                        "tags": ["女僕", "獸耳"],
                    }
                ]
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return None

    # 1. Author catalog expansion pulls sibling tankobon 1090172 when initial query hits 642677
    auto_q = [ExtractedClue(query="ワンショットアンダーパピー", kind="title", weight=1.5, source_engine="saucenao")]
    all_c = [
        *auto_q,
        ExtractedClue(query="デコ×デコ", kind="title", weight=1.35, source_engine="yandex"),
    ]
    cands = asyncio.run(
        match_clues_to_jm(
            auto_queries=auto_q,
            all_clues=all_c,
            hits=[UpstreamHit(engine="yandex", title="デコ×デコ")],
            jm_client=AuthorExpandJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=True,
        )
    )
    ids = [c.album_id for c in cands]
    assert "642677" in ids
    assert "1090172" in ids

    # 2. Fallback tag recall activates when primary queries yield nothing, marking is_fallback and 特征推测
    fb_cands = asyncio.run(
        match_clues_to_jm(
            auto_queries=[ExtractedClue(query="完全不存在的词", kind="title", weight=0.9, source_engine="ocr")],
            all_clues=[],
            hits=[],
            jm_client=AuthorExpandJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            fallback_tag_queries=["女僕 獸耳"],
        )
    )
    assert len(fb_cands) == 1
    assert fb_cands[0].album_id == "1474680"
    assert fb_cands[0].is_fallback is True
    assert fb_cands[0].score <= 52.0
    assert fb_cands[0].match_reasons[0] == "特征推测"


def test_two_char_ocr_stopword_does_not_outrank_compound_plus_title():
    from app.engines.ocr import extract_ocr_clues_from_lines

    ocr_hits = extract_ocr_clues_from_lines([("昨天我可是", 0.96), ("可是", 0.95), ("禁曼天堂", 0.95)])
    assert all("可是" not in h.title and "禁曼天堂" not in h.title for h in ocr_hits)

    # Even if a 2-char OCR clue slips in, it must never outscore an exact '+' title segment match
    clues = [
        ExtractedClue(query="可是", kind="title", weight=0.95, source_engine="ocr"),
        ExtractedClue(query="とろかし上手の高木さん", kind="title", weight=1.32, source_engine="google_lens"),
    ]
    noise_cand = {
        "album_id": "1254520",
        "title": "不可以看!可是又特彆想給你看!",
        "author": "あきのじ",
        "tags": [],
    }
    target_cand = {
        "album_id": "187512",
        "title": "[冊語草堂+變之人無修正] (C96) [ぽぽちち (八尋ぽち)] とろかし上手の高木さん + それでも步はハメてくる",
        "author": "八尋ぽち",
        "tags": [],
    }
    noise_score, _ = score_candidate(noise_cand, clues, [], ["可是"])
    target_score, target_reasons = score_candidate(target_cand, clues, [], ["とろかし上手の高木さん"])
    assert noise_score < 50.0
    assert target_score >= 85.0
    assert "核心书名高度匹配" in target_reasons
    assert target_score > noise_score + 35.0


def test_placeholder_author_no_self_inflation_and_short_token_guard():
    clues = [
        ExtractedClue(query="HIGH", kind="title", weight=1.812, source_engine="yandex"),
        ExtractedClue(query="Melty Sugar Drop", kind="title", weight=1.728, source_engine="yandex"),
    ]
    unrelated_long = {
        "album_id": "1452220",
        "title": "High Lord Inquisitor Dzhugashvili versus Heresiarch Schicklgruber (屑鐵個人漢化)",
        "author": "不確定",
        "tags": ["純男性", "非H"],
    }
    score_unrelated, reasons_unrelated = score_candidate(unrelated_long, clues, [], ["HIGH", "high land", "不確定"])
    assert score_unrelated < 45.0
    assert "画师/社团完全吻合" not in reasons_unrelated
    assert "画师/社团相似" not in reasons_unrelated

    class SeedExpandJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            if "完全命中" in query:
                return [
                    {
                        "album_id": "700001",
                        "title": "[正常画师] 完全命中的测试作品",
                        "author": "正常画师",
                        "tags": [],
                    },
                    {
                        "album_id": "700002",
                        "title": "[不確定] High Completely Unrelated",
                        "author": "不確定",
                        "tags": [],
                    },
                ]
            if query == "正常画师":
                return [
                    {
                        "album_id": "700001",
                        "title": "[正常画师] 完全命中的测试作品",
                        "author": "正常画师",
                        "tags": [],
                    },
                    {
                        "album_id": "700003",
                        "title": "[正常画师] 同画师单行本合集",
                        "author": "正常画师",
                        "tags": ["單行本"],
                    },
                ]
            if query == "不確定":
                raise AssertionError("Placeholder author should never be expanded")
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return None

    cands = asyncio.run(
        match_clues_to_jm(
            auto_queries=[ExtractedClue(query="完全命中的测试作品", kind="title", weight=1.5, source_engine="ehentai")],
            all_clues=[ExtractedClue(query="完全命中的测试作品", kind="title", weight=1.5, source_engine="ehentai")],
            hits=[],
            jm_client=SeedExpandJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=True,
        )
    )
    by_id_c = {c.album_id: c for c in cands}
    assert "700001" in by_id_c
    assert "700003" in by_id_c  # Sibling discovered by seed author expansion
    assert "画师/社团完全吻合" not in by_id_c["700001"].match_reasons  # Seed album must not self-inflate
    assert by_id_c["700001"].matched_queries == ["完全命中的测试作品"]


def test_jp_shinjitai_scoring_and_anti_inflation():
    clues = [
        ExtractedClue(query="夜桜の悪魔剣士", kind="title", weight=1.4, source_engine="ehentai"),
        ExtractedClue(query="夜桜", kind="title", weight=1.2, source_engine="ehentai"),
        ExtractedClue(query="山田 夜桜の悪魔剣士", kind="author_title", weight=1.1, source_engine="ehentai"),
    ]
    cand = {
        "album_id": "880011",
        "title": "[山田] 夜櫻的惡魔劍士 [中國翻譯]",
        "author": "山田",
        "tags": [],
    }
    # Same-engine derived title substrings must not inflate cross-engine bonus to "2/3 路线索交叉命中"
    score_single_src, reasons_single = score_candidate(
        cand,
        clues,
        [],
        ["夜桜の悪魔剣士", "夜桜", "山田 夜桜の悪魔剣士"],
    )
    assert score_single_src >= 70.0
    assert not any("路线索交叉命中" in r for r in reasons_single)

    # Distinct engines/dimensions DO earn cross-validation bonus
    multi_clues = [
        ExtractedClue(query="夜桜の悪魔剣士", kind="title", weight=1.4, source_engine="ehentai"),
        ExtractedClue(query="山田", kind="author", weight=1.1, source_engine="saucenao"),
    ]
    score_multi, reasons_multi = score_candidate(cand, multi_clues, [], ["夜桜の悪魔剣士", "山田"])
    assert score_multi > score_single_src
    assert "2 路线索交叉命中" in reasons_multi


def test_version_grouping_placeholder_authors_and_distinct_episodes():
    assert normalize_work_group_key("同人系列 第1話 [中国翻訳]") != normalize_work_group_key("同人系列 第2話 [中国翻訳]")

    c_p1_cn = JmCandidate(album_id="201", title="[高嶋] 校园故事 第1话 [中国翻訳]", author="不確定", score=86.0)
    c_p1_raw = JmCandidate(album_id="202", title="[高嶋] 校园故事 第1話 [DL版]", author="高嶋", score=85.0)
    c_p2 = JmCandidate(album_id="203", title="[高嶋] 校园故事 第2话 [中国翻訳]", author="高嶋", score=85.5)

    grouped = group_candidate_versions([c_p1_raw, c_p1_cn, c_p2])
    assert len(grouped) == 2  # Episode 1 collapses with placeholder author; Episode 2 stays separate
    ep1 = next(c for c in grouped if "201" == c.album_id or any(a.album_id == "201" for a in c.alt_versions))
    assert ep1.album_id == "201"
    assert [a.album_id for a in ep1.alt_versions] == ["202"]


def test_character_material_tag_bonus_and_weak_guard():
    hits = [UpstreamHit(engine="wd14", title="ブルーアーカイブ ホシノ", characters="ホシノ", material="碧蓝档案")]
    c_char_match = {"album_id": "301", "title": "夏日的海边故事", "author": "", "tags": ["碧蓝档案", "ホシノ"]}
    c_mat_only = {"album_id": "302", "title": "完全无关路人本", "author": "", "tags": ["碧蓝档案"]}

    s_char, r_char = score_candidate(c_char_match, [], hits, [])
    s_mat, _ = score_candidate(c_mat_only, [], hits, [])
    assert "角色/原作标签吻合" in r_char
    assert s_char > s_mat
    assert s_mat <= 34.5  # Material-only without title/author remains weak-capped


def test_jm_cache_reuse_and_query_relaxation():
    search_calls: list[str] = []
    detail_calls: list[str] = []

    class CachedRelaxJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            search_calls.append(query)
            if query == "超长副标题测试作品":
                return [
                    {"album_id": "555001", "title": "[测试画师] 超长副标题测试作品：完全版", "author": "测试画师", "tags": ["纯爱"]}
                ]
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            detail_calls.append(album_id)
            return {"album_id": album_id, "title": "[测试画师] 超长副标题测试作品：完全版", "author": "测试画师", "tags": ["纯爱"], "page_count": 20}

    s_cache: dict[str, list[dict]] = {}
    d_cache: dict[str, dict | None] = {}
    long_clue = ExtractedClue(query="超长副标题测试作品：完全未收录后缀篇", kind="title", weight=1.4, source_engine="yandex")

    cands1 = asyncio.run(
        match_clues_to_jm(
            auto_queries=[long_clue],
            all_clues=[long_clue],
            hits=[],
            jm_client=CachedRelaxJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=False,
            search_cache=s_cache,
            detail_cache=d_cache,
        )
    )
    assert any(c.album_id == "555001" for c in cands1)
    assert len(search_calls) == 2  # Original long query + relaxed short query
    first_detail_count = len(detail_calls)

    # Wave 2 rerun with identical queries must hit caches cleanly with 0 extra JM API calls
    cands2 = asyncio.run(
        match_clues_to_jm(
            auto_queries=[long_clue],
            all_clues=[long_clue],
            hits=[],
            jm_client=CachedRelaxJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=False,
            search_cache=s_cache,
            detail_cache=d_cache,
        )
    )
    assert any(c.album_id == "555001" for c in cands2)
    assert len(search_calls) == 2
    assert len(detail_calls) == first_detail_count


def test_wave1_high_confidence_helper():
    from app.server import _is_wave1_high_confidence

    strong = JmCandidate(album_id="1", title="T", score=93.0, match_reasons=["核心书名高度匹配", "画师/社团完全吻合"])
    direct = JmCandidate(album_id="2", title="T2", score=96.0, match_reasons=["直连车牌命中"])
    weak_fb = JmCandidate(album_id="3", title="T3", score=95.0, is_fallback=True, match_reasons=["直连车牌命中"])
    mid = JmCandidate(album_id="4", title="T4", score=89.0, match_reasons=["核心书名高度匹配", "画师/社团完全吻合"])

    assert _is_wave1_high_confidence([strong]) is True
    assert _is_wave1_high_confidence([direct]) is True
    assert _is_wave1_high_confidence([weak_fb]) is False
    assert _is_wave1_high_confidence([mid]) is False


def test_jm_and_query_formatting_fallback_and_core_relaxation():
    assert _format_jm_and_query("原神 甘雨") == "+原神 +甘雨"
    assert _format_jm_and_query("八尋ぽち 高木さん") == "+八尋ぽち +高木さん"
    assert _format_jm_and_query("Pure English Title") == "Pure English Title"
    assert _format_jm_and_query("+原神 +甘雨") == "+原神 +甘雨"

    seen_queries: list[str] = []

    class AndFallbackJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            seen_queries.append(query)
            if query == "+高嶋しょあ +曖昧":
                return []
            if query == "曖昧":
                return [{"album_id": "900001", "title": "[高嶋しょあ] 曖昧アイデンティティ", "author": "高嶋しょあ", "tags": []}]
            if query == "曖昧アイデンティティ":
                return [{"album_id": "900002", "title": "[HIGH:LAND (高嶋しょあ)] 曖昧アイデンティティ", "author": "高嶋しょあ", "tags": []}]
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return None

    # 1) AND query returning 0 falls back to discriminative tail token
    cands_and = asyncio.run(
        match_clues_to_jm(
            auto_queries=[ExtractedClue(query="高嶋しょあ 曖昧", kind="author_title", weight=1.2, source_engine="ehentai")],
            all_clues=[],
            hits=[],
            jm_client=AndFallbackJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=False,
        )
    )
    assert "+高嶋しょあ +曖昧" in seen_queries
    assert "曖昧" in seen_queries
    assert cands_and and cands_and[0].album_id == "900001"

    # 2) Long unbracketed doujin query relaxes to longest CJK/kana core segment rather than circle name
    seen_queries.clear()
    long_c = ExtractedClue(
        query="HIGH.LAND (高嶋しょあ) 曖昧アイデンティティ (ブルーアーカイブ)",
        kind="title",
        weight=1.4,
        source_engine="yandex",
    )
    cands_rel = asyncio.run(
        match_clues_to_jm(
            auto_queries=[long_c],
            all_clues=[long_c],
            hits=[],
            jm_client=AndFallbackJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=False,
        )
    )
    assert "曖昧アイデンティティ" in seen_queries
    assert "HIGH.LAND" not in seen_queries
    assert cands_rel and cands_rel[0].album_id == "900002"


def test_cross_engine_title_consensus_bonus_in_scoring():
    cand = {"album_id": "888001", "title": "[作者X] 秘密温泉:混汤旅馆", "author": "作者X", "tags": []}
    c_single = [ExtractedClue(query="秘密温泉:混汤旅馆", kind="title", weight=1.2, source_engine="yandex", source_engines=["yandex"])]
    c_multi = [
        ExtractedClue(
            query="秘密温泉:混汤旅馆",
            kind="title",
            weight=1.2,
            source_engine="yandex",
            source_engines=["ehentai", "google_lens", "yandex"],
        )
    ]
    s1, r1 = score_candidate(cand, c_single, [], ["秘密温泉:混汤旅馆"])
    s3, r3 = score_candidate(cand, c_multi, [], ["秘密温泉:混汤旅馆"])
    assert "多引擎交叉印证" not in r1
    assert "多引擎交叉印证" in r3
    assert s3 > s1


def test_v21_same_engine_eh_stacking_does_not_bury_google_lens_truth():
    from app.jm.clue_extractor import extract_clues_from_hits

    hits = [
        UpstreamHit(
            engine="google_lens",
            title="あねぬま。~清楚なお義姉さんは僕を優しく蹂躙する",
            similarity=88.0,
        ),
        UpstreamHit(engine="ehentai", title="[gonza] 続・友達の母親", author="gonza", similarity=92.0, source_site="跨站 GData 还原"),
        UpstreamHit(engine="ehentai", title="[gonza] 新・友達の母親", author="gonza", similarity=92.0, source_site="跨站 GData 还原"),
        UpstreamHit(engine="ehentai", title="[gonza] ゾクゾク 友達の母親", author="gonza", similarity=92.0, source_site="跨站 GData 还原"),
        UpstreamHit(engine="ehentai", title="[gonza] 続・友達の母親 新婚生活編III", author="gonza", similarity=92.0, source_site="跨站 GData 还原"),
    ]
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=10)

    gonza_cand = {
        "album_id": "1466640",
        "title": "新．朋友的馬麻(下) [gonza] 新・友達の母親（下） [中國翻譯] [無修正] [DL版]",
        "author": "gonza",
        "tags": [],
    }
    g_score, g_reasons = score_candidate(
        gonza_cand,
        all_c,
        hits,
        ["続・友達の母親", "新・友達の母親", "ゾクゾク 友達の母親", "続・友達の母親 新婚生活編III", "gonza"],
    )
    assert "画师/社团完全吻合" not in g_reasons
    assert not any("路线索交叉命中" in r for r in g_reasons)
    assert g_score < 100.0

    truth_row = {
        "album_id": "1469294",
        "title": "[禁漫漢化組](C108)[ぽんたろ家(ぽんたろ)]あねぬま。～清楚なお義姉さんは僕を優しく蹂躙する～[中國翻譯]",
        "author": "ぽんたろ",
        "tags": [],
    }

    class V21JmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            if "あねぬま" in query:
                return [truth_row]
            if "友達の母親" in query or "gonza" in query:
                return [
                    gonza_cand,
                    {
                        "album_id": "403887",
                        "title": "[gonza] 續・友達の母親 + イラストカード [中國翻譯]",
                        "author": "gonza",
                        "tags": [],
                    },
                ]
            return []

        async def get_album_detail(self, album_id: str, cfg: AppConfig):
            return None

    cands = asyncio.run(
        match_clues_to_jm(
            auto_queries=auto_q,
            all_clues=all_c,
            hits=hits,
            jm_client=V21JmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            expand_authors=False,
        )
    )
    grouped = group_candidate_versions(cands)
    assert grouped[0].album_id == "1469294"


def test_uncorroborated_vlm_scores_below_visual_engine_and_no_self_visual_bonus():
    cand_vlm = {"album_id": "292237", "title": "オフィス肉便器", "author": "", "tags": []}
    cand_gl = {"album_id": "999001", "title": "徐福ちゃん", "author": "", "tags": []}

    vlm_clue = [ExtractedClue(query="オフィス肉便器", kind="title", weight=0.918, source_engine="vlm", source_engines=["vlm"])]
    vlm_hits = [UpstreamHit(engine="vlm", title="オフィス肉便器", similarity=90.0)]
    s_vlm, r_vlm = score_candidate(cand_vlm, vlm_clue, vlm_hits, ["オフィス肉便器"])

    gl_clue = [ExtractedClue(query="徐福ちゃん", kind="title", weight=1.318, source_engine="google_lens", source_engines=["google_lens"])]
    gl_hits = [UpstreamHit(engine="google_lens", title="徐福ちゃん", similarity=88.0)]
    s_gl, _ = score_candidate(cand_gl, gl_clue, gl_hits, ["徐福ちゃん"])

    assert s_vlm < s_gl
    assert s_vlm <= 78.5  # No +6.0 visual bonus from VLM's own similarity=90.0

    corr_clue = [
        ExtractedClue(
            query="徐福ちゃん",
            kind="title",
            weight=1.476,
            source_engine="google_lens",
            source_engines=["google_lens", "vlm"],
        )
    ]
    corr_hits = [
        UpstreamHit(engine="google_lens", title="徐福ちゃん", similarity=88.0),
        UpstreamHit(engine="vlm", title="徐福ちゃん", similarity=90.0),
    ]
    s_corr, r_corr = score_candidate(cand_gl, corr_clue, corr_hits, ["徐福ちゃん"])
    assert "多引擎交叉印证" in r_corr
    assert s_corr > s_vlm
    assert s_corr > s_gl
    assert "多引擎交叉印证" not in r_vlm


def test_collect_niche_creator_leads_respects_hint_sweep_guard_and_dedup():
    from app.jm.matcher import collect_niche_creator_leads

    all_clues = [
        ExtractedClue(query="不確定", kind="author", weight=1.2, source_engine="yandex"),
        ExtractedClue(query="eh_sweep_artist", kind="author", weight=1.08, source_engine="ehentai"),
        ExtractedClue(query="low_conf_creator", kind="author", weight=0.70, source_engine="saucenao"),
        ExtractedClue(query="HintArtist", kind="author", weight=0.90, source_engine="bing"),
    ]
    hits = [
        UpstreamHit(engine="ehentai", title="Work 1", author="eh_sweep_artist"),
        UpstreamHit(engine="ehentai", title="Work 2", author="eh_sweep_artist"),
        UpstreamHit(engine="ehentai", title="Work 3", author="eh_sweep_artist"),
        UpstreamHit(engine="saucenao", title="Some Hit", author="hit_only_artist"),
    ]
    leads = collect_niche_creator_leads(all_clues, hits, [], hint_author="HintArtist", max_creators=3)
    assert leads[0] == "HintArtist"
    assert "low_conf_creator" in leads
    assert "hit_only_artist" in leads
    assert "eh_sweep_artist" not in leads
    assert "不確定" not in leads
    assert len(leads) == 3


def test_expand_niche_author_candidates_skips_scanned_and_reuses_cache():
    from app.jm.matcher import expand_niche_author_candidates

    calls: list[str] = []

    class NicheJmClient:
        async def search(self, query: str, cfg: AppConfig, page: int = 1):
            calls.append(query)
            if query == "HintArtist":
                return [
                    {"album_id": "100", "title": "[HintArtist] Already Scanned", "author": "HintArtist", "tags": []},
                    {"album_id": "200", "title": "[HintArtist] Hidden Niche Gem", "author": "HintArtist", "tags": ["中文"]},
                ]
            if query == "OtherArtist":
                return [
                    {"album_id": "300", "title": "[OtherArtist] Side Work", "author": "OtherArtist", "tags": []},
                ]
            return []

    cache: dict[str, list[dict]] = {
        "otherartist": [{"album_id": "300", "title": "[OtherArtist] Side Work", "author": "OtherArtist", "tags": []}],
    }
    cands = asyncio.run(
        expand_niche_author_candidates(
            ["HintArtist", "OtherArtist"],
            existing_album_ids={"100"},
            jm_client=NicheJmClient(),  # type: ignore[arg-type]
            cfg=AppConfig(),
            search_cache=cache,
            hint_author="HintArtist",
        )
    )
    assert calls == ["HintArtist"]  # OtherArtist reused search_cache with 0 extra calls
    by_id = {c.album_id: c for c in cands}
    assert "100" not in by_id
    assert by_id["200"].score == 58.0
    assert by_id["200"].match_reasons == ["指定画师/社团检索"]
    assert by_id["300"].score == 48.0
    assert by_id["300"].match_reasons == ["画师顺藤摸瓜候选"]


def test_group_candidate_versions_merges_abbreviated_same_work_and_keeps_part1_separate():
    from app.engines.models import PageMatchInfo

    raw_p2 = JmCandidate(
        album_id="1478958",
        title="生意氣メイドにばかにされながらえっちする話2 (オリジナル)",
        author="むおと",
        score=100.0,
        page_match=PageMatchInfo(verified=True, method="visual", page_index=17),
    )
    cn_p2 = JmCandidate(
        album_id="1479169",
        title="[むおとラボ (むおと)] 生意氣メイドにかくしてたえっちな本が見つかってばかにされながらえっちする話。2 [中國翻譯]",
        author="むおと",
        score=73.9,
    )
    cn_p1 = JmCandidate(
        album_id="1238695",
        title="[むおとラボ (むおと)] 生意氣メイドにかくしてたえっちな本が見つかってばかにされながらえっちする話。 [中國翻譯]",
        author="むおと",
        score=73.9,
    )
    grouped = group_candidate_versions([raw_p2, cn_p1, cn_p2])
    assert len(grouped) == 2
    top = grouped[0]
    assert top.album_id == "1478958"
    assert [a.album_id for a in top.alt_versions] == ["1479169"]
    assert grouped[1].album_id == "1238695"





