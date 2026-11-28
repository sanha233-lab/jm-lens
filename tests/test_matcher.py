"""Unit tests for JMComic candidate scoring and async matching."""

import asyncio

from app.config import AppConfig
from app.engines.models import ExtractedClue, UpstreamHit
from app.jm.matcher import match_clues_to_jm, score_candidate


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



