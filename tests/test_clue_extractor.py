"""Unit tests for doujinshi title parsing and JM clue extraction."""

from app.engines.models import UpstreamHit
from app.jm.clue_extractor import (
    clean_yandex_segments,
    clean_yandex_typed_segments,
    extract_clues_from_hits,
    split_dual_titles,
    strip_doujin_brackets,
    to_simplified,
    to_traditional,
)


def test_strip_doujin_brackets_full_pattern():
    raw = "(C103) [ExampleCircle (山田太郎)] 夏の夜の夢 | 夏夜之梦 [XX漢化組] [中国翻訳] [DL版] [無修正]"
    circle, author, clean = strip_doujin_brackets(raw)
    assert circle == "ExampleCircle"
    assert author == "山田太郎"
    assert clean == "夏の夜の夢 | 夏夜之梦"


def test_strip_doujin_brackets_author_only_and_leading_tag():
    raw = "[PixivAuthor] 【个人汉化】星空の約束 [Digital]"
    circle, author, clean = strip_doujin_brackets(raw)
    assert circle == ""
    assert author == "PixivAuthor"
    assert clean == "星空の約束"


def test_split_dual_titles():
    parts = split_dual_titles("秘密の放課後 | 秘密的放學後 [無修正]")
    assert parts == ["秘密の放課後", "秘密的放學後"]


def test_extract_clues_from_hits_variants_and_dedup():
    hits = [
        UpstreamHit(
            engine="saucenao",
            title="[CircleX (ArtistA)] 迷宮の少女 [Chinese] [DL版]",
            title_jp="[CircleX (ArtistA)] 迷宮の少女 | 迷宫的少女 [中国翻訳]",
            author="ArtistA",
            circle="CircleX",
            similarity=91.5,
        ),
        UpstreamHit(
            engine="iqdb",
            title="Danbooru 匹配 (Best match)",
            similarity=88.0,
        ),
    ]
    auto_queries, all_clues = extract_clues_from_hits(hits)
    queries_text = [c.query for c in all_clues]

    assert "迷宮の少女" in queries_text
    assert "迷宫的少女" in queries_text
    assert "迷宮的少女" in queries_text  # Traditional variant of 迷宫的少女
    assert "ArtistA" in queries_text
    assert "CircleX" in queries_text
    assert all("Danbooru" not in q for q in queries_text)
    assert len(auto_queries) <= 6
    assert len({q.query.casefold() for q in all_clues}) == len(all_clues)


def test_clean_yandex_segments_and_consensus_priority():
    s1 = clean_yandex_segments("あ ん ぼ-る 義 妹 の 友 達 が 抜 い て く る - 日 语 版 同 ")
    assert "あんぼーる" in s1
    assert "義妹の友達が抜いてくる" in s1

    typed = clean_yandex_typed_segments("あ ん ぼ-る 義 妹 の 友 達 が 抜 い て く る")
    assert ("あんぼーる", "author") in typed
    assert ("義妹の友達が抜いてくる", "title") in typed

    hits = [
        UpstreamHit(
            engine="yandex",
            title="あ ん ぼ-る 義 妹 の 友 達 が 抜 い て く る - 日 语 版 同 ",
            url="https://site-a.example/1",
        ),
        UpstreamHit(
            engine="yandex",
            title="義 妹 の 友 達 が 抜 い て く る Hentai あ ん ぼ-る",
            url="https://site-b.example/2",
        ),
        UpstreamHit(
            engine="saucenao",
            title="Unrelated Low Confidence Guess",
            similarity=44.0,
        ),
    ]
    auto_queries, all_clues = extract_clues_from_hits(hits)
    top_queries = [c.query for c in auto_queries]
    assert "義妹の友達が抜いてくる" in top_queries
    assert "あんぼーる" in top_queries
    assert any(c.query == "あんぼーる" and c.kind == "author" for c in all_clues)
    assert all("Unrelated Low Confidence Guess" != c.query for c in auto_queries)


def test_yandex_rank_decay_and_distinct_domain_consensus():
    # Top 2 hits from two distinct domains vs 3 mirror hits at rank 12..14
    hits = [
        UpstreamHit(engine="yandex", title="本命タイトル", url="https://a.com/1"),
        UpstreamHit(engine="yandex", title="本命タイトル", url="https://b.com/2"),
    ]
    for i in range(10):
        hits.append(UpstreamHit(engine="yandex", title=f"関係ない漫画{i}", url=f"https://filler{i}.com/{i}"))
    # Rank 12..14 repeated mirror noise
    for i in range(3):
        hits.append(UpstreamHit(engine="yandex", title="末尾の誤検出タイトル", url=f"https://tail{i}.com/{i}"))

    auto_queries, _ = extract_clues_from_hits(hits)
    queries = [c.query for c in auto_queries]
    assert queries[0] == "本命タイトル"
    assert "末尾の誤検出タイトル" not in queries


def test_yandex_aggregator_noise_rejected_and_ocr_clues_preserved():
    hits = [
        UpstreamHit(
            engine="yandex",
            title='Chapter 98 Gift "Mugen Gacha" de Level 9999 - Online Manhwa, Manga and Webtoons for Free at ToonFreak',
            url="https://toonfreak.net/1",
        ),
        UpstreamHit(
            engine="yandex",
            title="漫 蛙 漫 画-ManWa 腐 宅 漫 画 网-最 新 最 狂 最 火 的 漫 画 网",
            url="https://manwa.me/1",
        ),
        UpstreamHit(
            engine="ocr",
            title="神聖騎士狄安娜的墮落",
            author="い〜どぅ〜",
            similarity=92.0,
        ),
        UpstreamHit(
            engine="ocr",
            title="神聖騎士 狄安娜",
            similarity=80.0,
        ),
    ]
    auto_queries, all_clues = extract_clues_from_hits(hits)
    auto_text = [c.query for c in auto_queries]
    all_text = [c.query for c in all_clues]

    for bad in ("and Webtoons for", "at ToonFreak", "Manhwa", "漫蛙漫画-ManWa 腐宅漫画网-最新最狂最火的"):
        assert bad not in all_text

    assert "神聖騎士狄安娜的墮落" in auto_text or "神聖騎士 狄安娜" in auto_text
    assert any(c.source_engine == "ocr" for c in auto_queries)


def test_single_domain_yandex_sc_tc_no_double_slot_and_ocr_priority():
    hits = [
        UpstreamHit(engine="yandex", title="Completely Different A", url="https://a1.example/1"),
        UpstreamHit(engine="yandex", title="Completely Different A", url="https://a2.example/1"),
        UpstreamHit(engine="yandex", title="Completely Different B", url="https://b1.example/2"),
        UpstreamHit(
            engine="yandex",
            title="Pixiv f-m-e-p (40082636) 轨 迹 系 列 #29 Chinese AI Generated",
            url="https://manwa.me/book/123",
        ),
        UpstreamHit(engine="ocr", title="神聖士狄安娜", similarity=78.0),
        UpstreamHit(engine="ocr", title="狄安娜", similarity=78.0),
        UpstreamHit(engine="ocr", title="神聖畸士", similarity=78.0),
    ]
    auto_queries, _ = extract_clues_from_hits(hits)
    auto_text = [c.query for c in auto_queries]

    fmep_variants = [q for q in auto_text if "轨迹系列" in q or "軌跡系列" in q]
    assert len(fmep_variants) <= 1

    ocr_queries = [c.query for c in auto_queries if c.source_engine == "ocr"]
    assert "神聖士狄安娜" in ocr_queries
    assert "狄安娜" in ocr_queries


def test_clean_yandex_symmetric_x_and_domain_aggregator_noise_filter():
    hits = [
        UpstreamHit(engine="yandex", title="ExHentai.org", url="https://exhentai.org/g/1/a"),
        UpstreamHit(engine="yandex", title="akuma.moe", url="https://akuma.moe/g/1"),
        UpstreamHit(engine="yandex", title="第 109 頁\xa0-\xa0メ ツ ブ シ デ コ × デ コ + ", url="https://site1.example/1"),
        UpstreamHit(engine="yandex", title="第 109 頁 - メ ツ ブ シ デ コ × デ コ +", url="https://site2.example/2"),
        UpstreamHit(engine="yandex", title="エ ロ ム ビ ブ ロ グ - 無料エロ漫画", url="https://eromubi.example/3"),
        UpstreamHit(engine="google_lens", title="萌幻之乡 同人图集/有修正/AI】Amiyako 大佬作品deepseek：偷啃被发现 ...", similarity=88.0),
    ]
    auto_queries, all_clues = extract_clues_from_hits(hits, max_auto_queries=10)
    all_text = [c.query for c in all_clues]
    auto_text = [c.query for c in auto_queries]

    assert all(bad not in all_text for bad in ("ExHentai.org", "akuma.moe", "org", "エロムビブログ"))
    assert "メツブシ" in all_text
    assert "デコ×デコ" in all_text
    assert "Amiyako" in auto_text
    assert "Free" not in all_text and "Read" not in all_text and "NEWS" not in all_text
    assert len(auto_queries) <= 10


def test_episode_suffix_and_google_lens_publisher_noise_filtered():
    hits = [
        UpstreamHit(engine="yandex", title="魔 砲 少 女 シ エ ス タ 第 1-2 話", url="https://y.example/1"),
        UpstreamHit(engine="google_lens", title="Amiyako 大佬作品deepseek：偷啃被发现 ...", similarity=88.0),
        UpstreamHit(engine="google_lens", title="KADOKAWA 電撃文庫 - Free Read Page NEWS", similarity=78.0),
        UpstreamHit(engine="google_lens", title="takecomic.jp 竹コミ! 作品一覧", similarity=78.0),
    ]
    auto_queries, all_clues = extract_clues_from_hits(hits, max_auto_queries=10)
    auto_text = [c.query for c in auto_queries]
    all_text = [c.query for c in all_clues]

    assert "魔砲少女シエスタ" in all_text
    assert all("第 1-2 話" not in t for t in all_text)
    assert "Amiyako" in auto_text
    assert "偷啃被发现" in auto_text or "偷啃被發現" in auto_text
    assert all(bad not in all_text for bad in ("Free", "Read", "NEWS", "takecomic.jp 竹コミ! 作品一覧"))


def test_google_lens_site_prefix_and_compound_plus_bridge():
    from app.engines.google_lens import _strip_google_lens_site_affixes
    from app.jm.metadata_bridge import _clean_latin_search_query

    assert _strip_google_lens_site_affixes(
        "ERO-CLUSTER とろかし上手の高木さん | ERO-CLUSTER",
        "ERO-CLUSTER",
    ) == "とろかし上手の高木さん"
    assert _strip_google_lens_site_affixes(
        "HentaiPaw Torokashi Jouzu no Takagi-san + Soredemo Ayumu wa Hametekuru",
        "HentaiPaw",
    ) == "Torokashi Jouzu no Takagi-san + Soredemo Ayumu wa Hametekuru"

    latin_q = _clean_latin_search_query("HentaiPaw Torokashi Jouzu no Takagi-san + Soredemo Ayumu wa Hametekuru")
    assert latin_q == "Torokashi Jouzu no Takagi san"

    hits = [
        UpstreamHit(
            engine="google_lens",
            title="ERO-CLUSTER とろかし上手の高木さん | ERO-CLUSTER",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="google_lens",
            title="HentaiPaw Torokashi Jouzu no Takagi-san + Soredemo Ayumu wa Hametekuru",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="bing",
            title="Japanese Manga Character Dialogue Translation",
            similarity=75.0,
        ),
    ]
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=8)
    auto_txt = [c.query for c in auto_q]
    all_txt = [c.query for c in all_c]
    assert "とろかし上手の高木さん" in auto_txt
    assert "ERO-CLUSTER" not in all_txt
    assert "Japanese Manga Character Dialogue Translation" not in all_txt


def test_ehentai_jp_author_parody_strip_and_colon_circle():
    typed = clean_yandex_typed_segments("HIGH:LAND (Takashima Shoa) Melty Sugar Drop (Blue Archive)")
    assert all(seg.upper() != "HIGH" for seg, _ in typed)

    hits = [
        UpstreamHit(
            engine="yandex",
            title="Read HIGH:LAND (Takashima Shoa) Melty Sugar Drop (Blue Archive) English",
            url="https://site1.example/1",
        ),
        UpstreamHit(
            engine="yandex",
            title="HIGH:LAND (高 嶋 し ょ あ) メ ル テ ィ-シ ュ ガ--ド ロ ッ プ",
            url="https://site2.example/2",
        ),
        UpstreamHit(
            engine="bing",
            title="AI Manga Panel Translator | Yomu",
            similarity=78.0,
        ),
        UpstreamHit(
            engine="ehentai",
            title="[HIGH:LAND (高嶋しょあ)] メルティ・シュガー・ドロップ (ブルーアーカイブ) [韓国翻訳] [DL版]",
            author="takashima shoa",
            circle="high land",
            similarity=92.0,
        ),
    ]
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=8)
    auto_txt = [c.query for c in auto_q]
    all_txt = [c.query for c in all_c]
    weight_by_q = {c.query: c.weight for c in all_c}

    assert "HIGH" not in all_txt
    assert "Yomu" not in all_txt
    assert "AI Manga Panel Translator" not in all_txt
    assert "メルティ・シュガー・ドロップ" in auto_txt
    assert all("(ブルーアーカイブ)" not in t for t in all_txt)
    assert "高嶋しょあ" in all_txt
    assert "HIGH:LAND" in all_txt
    assert weight_by_q["高嶋しょあ"] > weight_by_q["takashima shoa"]
    assert weight_by_q["HIGH:LAND"] > weight_by_q["high land"]


def test_jp_shinjitai_normalization_and_cross_engine_consensus():
    assert to_simplified("夜桜の悪魔剣士") == "夜樱の恶魔剑士"
    assert to_traditional("夜桜の悪魔剣士") == "夜櫻の惡魔劍士"

    hits = [
        UpstreamHit(engine="yandex", title="夜桜の悪魔剣士", url="https://site1.example/1"),
        UpstreamHit(engine="ehentai", title="夜櫻の惡魔劍士", similarity=92.0),
        UpstreamHit(engine="bing", title="夜桜の悪魔剣士", similarity=80.0),
        UpstreamHit(engine="vlm", title="单一引擎幻觉标题", similarity=90.0),
    ]
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=8)
    by_q = {c.query: c for c in all_c}

    consensus_clue = by_q["夜櫻の惡魔劍士"]
    assert set(consensus_clue.source_engines) == {"bing", "ehentai", "yandex"}
    assert consensus_clue.weight > by_q["单一引擎幻觉标题"].weight
    assert auto_q[0].query == "夜櫻の惡魔劍士"


def test_character_material_series_cn_and_dlsite_rj_extraction():
    hits = [
        UpstreamHit(
            engine="wd14",
            title="ブルーアーカイブ ホシノ",
            characters="ホシノ",
            material="ブルーアーカイブ",
            similarity=78.0,
            extra={"series_cn": "碧蓝档案"},
        ),
        UpstreamHit(
            engine="google_lens",
            title="Some English Wrapper [RJ01234567]",
            url="https://www.dlsite.com/maniax/work/=/product_id/RJ01234567.html",
            similarity=88.0,
        ),
    ]
    _, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    all_txt = [c.query for c in all_c]
    assert "RJ01234567" in all_txt
    assert "ブルーアーカイブ ホシノ" in all_txt
    assert "碧蓝档案 ホシノ" in all_txt
    assert "ホシノ" in all_txt


def test_truncated_brackets_unbracketed_doujin_and_colon_title_preserved():
    hits = [
        UpstreamHit(
            engine="google_lens",
            title="冊語草堂] (C96) [ぽぽちち(八尋ぽち)] とろかし上手の高木さん+ ...",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="google_lens",
            title="槍間くるみの遊戯-湯けむり旅情編(3) (Souma Kurumi no Yuugi ...",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="google_lens",
            title="秘密温泉:混汤旅馆第1話在线阅读_高清无删减-绅士韩漫",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="yandex",
            title="HIGH:LAND (高 嶋 し ょ あ) 曖 昧 ア イ デ ン テ ィ テ ィ (ブ ル-ア-カ イ ブ) 中 国 翻 訳 D",
            url="https://telegra.ph/example",
        ),
    ]
    _, all_c = extract_clues_from_hits(hits, max_auto_queries=12)
    by_q = {c.query: c for c in all_c}

    assert "とろかし上手の高木さん" in by_q
    assert "八尋ぽち" in by_q and by_q["八尋ぽち"].kind == "author"
    assert "槍間くるみの遊戯-湯けむり旅情編" in by_q
    assert "秘密温泉:混汤旅馆" in by_q
    assert "曖昧アイデンティティ" in by_q
    assert "高嶋しょあ" in by_q and by_q["高嶋しょあ"].kind == "author"
    assert "HIGH:LAND" in by_q and by_q["HIGH:LAND"].kind == "circle"


def test_ehentai_rank_decay_and_web_noise_blocking():
    hits = [
        UpstreamHit(engine="google_lens", title="File:Noto Emoji v2.034 1f631.svg - Wikimedia Commons", similarity=88.0),
        UpstreamHit(engine="google_lens", title="5,100+ Scream Emoji Illustrations", similarity=88.0),
        UpstreamHit(engine="bing", title="Chinese To English Translation Of '不要看啊' And '但其实'", similarity=88.0),
        UpstreamHit(engine="bing", title="Black and White Anime Pfp Female - Pinterest", similarity=74.0),
        UpstreamHit(engine="yandex", title="Some Series - Bölüm 157 - Site", url="https://s1.example/1"),
        UpstreamHit(engine="ehentai", title="[作者A] 真实第一名作品", author="作者A", similarity=92.0),
        UpstreamHit(engine="ehentai", title="[作者B] 模糊第二名作品", author="作者B", similarity=92.0),
        UpstreamHit(engine="ehentai", title="[作者C] 模糊第三名作品", author="作者C", similarity=92.0),
    ]
    _, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    by_q = {c.query: c for c in all_c}

    for bad in (
        "Noto Emoji v2.034 1f631.svg",
        "5,100",
        "Bölüm 157",
        "Black and White Anime Pfp Female",
    ):
        assert bad not in by_q
    assert all("Translation" not in q for q in by_q)
    assert by_q["真实第一名作品"].weight > by_q["模糊第二名作品"].weight > by_q["模糊第三名作品"].weight


def test_yandex_bilingual_romaji_cjk_split_and_google_lens_jp_author():
    hits = [
        UpstreamHit(
            engine="yandex",
            title="C107) Kyockchokyock (Kyockcho) Majutsu Kyouiku 魔 术 教 育 (Fate/stay",
            url="https://site1.example/1",
        ),
        UpstreamHit(
            engine="google_lens",
            title="這個畫風熟悉的味道！ #604097 作者：きょくちょ ...",
            similarity=88.0,
        ),
    ]
    _, all_c = extract_clues_from_hits(hits, max_auto_queries=8)
    by_q = {c.query: c for c in all_c}
    assert "魔术教育" in by_q
    assert "魔術教育" in by_q
    assert "きょくちょ" in by_q and by_q["きょくちょ"].kind == "author"


def test_broken_fragment_rejects_serp_furniture():
    """SERP furniture arrives with the same weight across unrelated queries.

    "Visual search task" slipped through because the blacklist compared the whole
    string against the phrase "visual search". These rows occupied real clue slots
    in 7 of 25 benchmark cases.
    """
    from app.jm.clue_extractor import _is_broken_fragment

    for noise in (
        "8 BEST Image Search Engine Sites",
        "Guru99",
        "Visual search task",
        "TinEye Reverse Image Search",
        "MangaFreak",
        "Search Results For 'YO",
        "英語「japanese」の意味・読み方・表現",
    ):
        assert _is_broken_fragment(noise), noise

    for good in (
        "あねぬま。~清楚なお義姉さんを僕を優しく蹭躡",
        "生意気メイドにかくしてたえっちな本が",
        "姉活マッチング",
    ):
        assert not _is_broken_fragment(good), good


def test_normalize_unicode_folds_wave_dash_variants():
    """JM's index stores U+FF5E; clue text scraped from JP pages often carries U+301C.

    NFKC folds U+FF5E down to ASCII '~' but leaves U+301C untouched, so a title
    lifted from a web snippet used to search JM with zero rows even though the
    album existed and matched exactly.
    """
    from app.jm.clue_extractor import normalize_unicode

    wave_dash = "あねぬま。〜清楚なお義姉さん"
    fullwidth_tilde = "あねぬま。～清楚なお義姉さん"
    assert normalize_unicode(wave_dash) == normalize_unicode(fullwidth_tilde)
    assert normalize_unicode("A〜B") == "A~B"


def test_google_lens_outranks_ehentai_bridge_cluster_in_auto_queries():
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
    auto_q10, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    by_q = {c.query: c for c in all_c}

    gl_title = "あねぬま。~清楚なお義姉さんは僕を優しく蹂躙する"
    assert by_q[gl_title].weight > by_q["続・友達の母親"].weight
    auto_titles10 = [c.query for c in auto_q10 if c.kind in ("title", "title_tw", "title_cn", "author_title")]
    assert gl_title in auto_titles10
    assert auto_titles10[0] == gl_title

    auto_q4, _ = extract_clues_from_hits(hits, max_auto_queries=4)
    eh_title_slots = [c for c in auto_q4 if c.source_engine == "ehentai" and c.kind in ("title", "title_tw", "title_cn", "author_title")]
    assert len(eh_title_slots) <= 2


def test_vlm_lower_initial_weight_and_synthesized_no_fake_consensus():
    # 1. Uncorroborated visual VLM title ranks below real image engines yet still
    # enters auto_queries when it is the only signal.
    vlm_only_hits = [UpstreamHit(engine="vlm", title="オフィス肉便器", similarity=90.0)]
    auto_only, all_only = extract_clues_from_hits(vlm_only_hits, max_auto_queries=6)
    assert any(c.query == "オフィス肉便器" and c.weight >= 0.78 for c in auto_only)
    vlm_solo_w = next(c.weight for c in all_only if c.query == "オフィス肉便器")

    # 2. Synthesized VLM echoing an E-Hentai hit must NOT forge ["ehentai", "vlm"] consensus.
    echo_hits = [
        UpstreamHit(engine="google_lens", title="性知識イミダス", similarity=88.0),
        UpstreamHit(engine="ehentai", title="[SINK] オフィス肉便器", author="SINK", similarity=92.0, source_site="跨站 GData 还原"),
        UpstreamHit(
            engine="vlm",
            title="オフィス肉便器",
            title_jp="オフィス肉便器",
            author="SINK",
            similarity=93.0,
            source_site="VLM 跨引擎原名归并",
            extra={"vlm_synthesized": True},
        ),
    ]
    _, all_echo = extract_clues_from_hits(echo_hits, max_auto_queries=10)
    by_echo = {c.query: c for c in all_echo}
    assert vlm_solo_w < by_echo["性知識イミダス"].weight
    assert vlm_solo_w < by_echo["オフィス肉便器"].weight
    assert by_echo["オフィス肉便器"].source_engines == ["ehentai"]
    assert by_echo["オフィス肉便器"].weight <= 1.24

    # 3. Independent visual VLM agreeing with Google Lens DOES earn cross-engine consensus.
    corroborated_hits = [
        UpstreamHit(engine="google_lens", title="徐福ちゃん", similarity=88.0),
        UpstreamHit(engine="vlm", title="徐福ちゃん", similarity=90.0),
    ]
    _, all_corr = extract_clues_from_hits(corroborated_hits, max_auto_queries=6)
    corr_clue = next(c for c in all_corr if c.query == "徐福ちゃん")
    assert corr_clue.source_engines == ["google_lens", "vlm"]
    assert corr_clue.weight > by_echo["性知識イミダス"].weight


def test_nhentai_breadcrumb_strip_and_cross_script_gun_split():
    hits = [
        UpstreamHit(
            engine="google_lens",
            title="Itagaki shisutomo unmei wa shisezu丨板垣已死命运不死» nhentai",
            similarity=88.0,
        ),
        UpstreamHit(
            engine="google_lens",
            title="軟軟是壞孩子 » nhentai",
            similarity=78.0,
        ),
        UpstreamHit(
            engine="google_lens",
            title="正常中文丨不拆分标题",
            similarity=78.0,
        ),
    ]
    _, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    queries = {c.query for c in all_c}

    assert "板垣已死命运不死" in queries
    assert "板垣已死命運不死" in queries
    assert "軟軟是壞孩子" in queries
    assert "正常中文丨不拆分标题" in queries
    assert not any("»" in q or "nhentai" in q.lower() for q in queries)


def test_serp_ui_chrome_filtered_out_of_clues():
    noise_items = [
        "視覚探索",
        "探し物を見つける",
        "作品検索",
        "VisualSearch",
        "Visual Studio Code",
        "Build what comes next",
        "PsyToolkit",
        "Wikipedia",
        "CLIP STUDIO ASSETS",
        "哔哩哔哩",
        "AcFun弹幕视频网",
        "ヨドバシ.com",
        "このキャラ知ってる人教えてください",
        "Bingビジュアル検索ガイド:機能、使い方、ベストプラクティス",
        "漫画なら、めちゃコミック",
        "Easy Japanese Learn Japanese",
        "Japanese Manga Erotic Scenes",
        "Manga Scene With Ejaculation Dialogue",
        "Manga Character Injury Scene",
    ]
    hits = [UpstreamHit(engine="bing", title=item, similarity=88.0) for item in noise_items]
    hits.append(UpstreamHit(engine="ehentai", title="[みさお。] しまい×きょーだい", author="みさお。", similarity=92.0))

    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    all_queries = {c.query for c in all_c}
    auto_queries = {c.query for c in auto_q}

    for bad in noise_items:
        assert bad not in all_queries
        assert bad not in auto_queries
    assert "しまい×きょーだい" in all_queries
    assert "しまい×きょーだい" in auto_queries


def test_saucenao_creator_prefix_becomes_author_and_not_title():
    from pyquery import PyQuery as pq

    from app.engines.saucenao import _parse_web_result_block

    html = """
    <div class="result">
      <div class="resultsimilarityinfo">79.4%</div>
      <div class="resultimage"><img src="/images/sample.jpg" /></div>
      <div class="resulttitle">Creator: pyon-kti</div>
      <div class="resultcontentcolumn">
        <a href="https://www.pixiv.net/en/users/12345">pixiv</a>
      </div>
    </div>
    """
    parsed_hit = _parse_web_result_block(pq(html))
    assert parsed_hit is not None
    assert parsed_hit.author == "pyon-kti"
    assert parsed_hit.title == ""

    hits = [
        UpstreamHit(engine="saucenao", title="Creator: takashima shoa", similarity=82.0),
        UpstreamHit(engine="yandex", title="[HIGH:LAND (高嶋しょあ)] 放課後共犯者", similarity=85.0),
    ]
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    all_titles = {c.query for c in all_c if c.kind in ("title", "title_tw", "title_cn", "author_title")}
    all_authors = {c.query for c in all_c if c.kind == "author"}

    assert "takashima shoa" in all_authors
    assert "Creator" not in all_titles
    assert "Creator: takashima shoa" not in all_titles
    assert "Creator" not in {c.query for c in auto_q}


def test_new_bing_serp_and_scanlation_credit_noise_blocked():
    from app.engines.bing import _is_bing_noise
    from app.jm.clue_extractor import _is_broken_fragment

    noise_items = [
        "NHK WORLD-JAPAN",
        "Easy Japanese「やさしい日本語」 日本語(にほんご)の勉強",
        "ビジュアル検索(画像検索)とは?重要性と対策方法を解説",
        "认真你就输啦 (?ω?)ノ",
        "Japanese Manga Comic Panels",
        "Japanese Manga Face Sitting Art Style",
        "無料・試し読み漫画【約6万作品】",
        "老司机漫画",
        "翻译:比狼少",
    ]
    for item in noise_items:
        assert _is_broken_fragment(item), item

    assert _is_bing_noise("NHK WORLD-JAPAN", "https://www3.nhk.or.jp/nhkworld/") is True
    assert _is_bing_noise("Easy Japanese「やさしい日本語」", "https://www.nhk.or.jp/lesson/") is True
    assert _is_bing_noise("ビジュアル検索(画像検索)とは?", "https://example.jp/article") is True
    assert _is_bing_noise("认真你就输啦 (?ω?)ノ", "https://www.bilibili.com/read/cv1") is True
    assert _is_bing_noise("正常漫画标题 [作者名]", "https://example.org/g/123") is False

    hits = [UpstreamHit(engine="bing", title=item, similarity=86.0) for item in noise_items]
    hits.append(UpstreamHit(engine="ehentai", title="[みさお。] しまい×きょーだい", author="みさお。", similarity=92.0))
    auto_q, all_c = extract_clues_from_hits(hits, max_auto_queries=10)
    all_queries = {c.query for c in all_c}
    auto_queries = {c.query for c in auto_q}
    for item in noise_items:
        assert item not in all_queries
        assert item not in auto_queries
    assert "しまい×きょーだい" in auto_queries


def test_newly_observed_serp_junk_filtered():
    from app.engines.bing import _is_bing_noise
    from app.jm.clue_extractor import _is_broken_fragment

    for s in (
        "日本語学習におすすめのサイト10選!初心者・中級者向け会話や",
        "Japanese Vocabulary (Kotoba) from Beginner to Advanced",
        "大鸟可不敢乱转",
    ):
        assert _is_broken_fragment(s), s
        assert _is_bing_noise(s, "https://example.org/p"), s








