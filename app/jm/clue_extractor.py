"""Doujinshi / manga title parser and JMComic search clue extractor."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Iterable
from urllib.parse import urlparse

from zhconv import convert

from app.engines.models import EngineResult, ExtractedClue, UpstreamHit

# Tags inside brackets that represent language, edition, scanlator, or event noise
NOISE_TAG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:chinese|english|japanese|korean|spanish|russian|raw|translated)$", re.I),
    re.compile(r"^(?:french|german|italian|portuguese|thai|vietnamese|indonesian|polish|turkish|arabic|ukrainian|czech|dutch|hungarian|tagalog|oneshot|one-shot)$", re.I),
    re.compile(r"^(?:中国翻訳|中国語|中文|漢化|汉化|機翻|机翻|翻譯|翻译|無修正|无修正|修正|無修|无修)$", re.I),
    re.compile(r"(?:翻訳|翻譯|翻译|英訳|中訳|韓訳|露訳)$", re.I),
    re.compile(r"^(?:dl版|dl|digital|decensored|uncensored|censored|mosaic|full\s*color|全彩|彩漫|単行本|單行本|单行本|デジタル)$", re.I),
    re.compile(r"^(?:c\d{2,3}|comic1(?:☆\d+)?|comitia\d*|ff\d+|sc\d+|例大祭\d*|紅楼夢\d*|サンクリ\d*)$", re.I),
    re.compile(r"(?:漢化組|汉化组|漢化|汉化|翻譯組|翻译组|個人漢化|个人汉化|嵌字|掃圖|扫图|同人誌|同人志)$", re.I),
    re.compile(r"^(?:pixiv|twitter|x|fanbox|fantia|patreon|dlsite|fanza|melonbooks|booth|toranoana)$", re.I),
    re.compile(r"^(?:ai|ai生成|ai\s*generated|ongoing|complete|wip|sample|サンプル|\d+p|\d+ページ)$", re.I),
)

YANDEX_CJK_SEO_SUFFIX_RE = re.compile(
    r"(?:中国[翻翻譯][訳譯]?(?:\s*(?:DL\s*版|[无無]修.*|[A-Z]))?|中國[翻翻譯][訳譯]?(?:\s*(?:DL\s*版|[无無]修.*|[A-Z]))?|"
    r"日[语語]版(?:同.*)?|中文版.*|"
    r"在[线線][阅閱]?[读讀]?.*|免[费費]漫[画畫]?.*|無?料エロ.*|同人[志誌]?.*|全彩漫[画畫]?.*|"
    r"全[集彩].*|[无無]修.*|[\u4e00-\u9fff]{1,4}[個个]人[汉漢]化.*|[個个]人[汉漢]化.*|[汉漢]化[版組组]?|"
    r"漫蛙.*|腐宅.*|紳士漫.*|绅士漫.*|DL\s*版.*|漫[画畫]分[类類].*|"
    r"第\s*\d+(?:\s*[-~～/／]\s*\d+)?\s*[話话頁页回巻卷].*|"
    r"(?<=[\u4e00-\u9fff\u3040-\u30ff]{4})漫[画畫]|(?<=\s)[A-Z]|"
    r"最新最狂.*|最火的.*|更新[状狀][态態].*|[连連][载載]中.*)$",
    re.I,
)
WEB_PUBLISHER_NOISE_RE = re.compile(
    r"(?:電撃文庫|電撃の新文芸|ヤンジャン|ヤングジャンプ|ツイコミ|サンデーうぇぶり|カドコミ|"
    r"オーバーラップ|つばさ文庫|芳文社|週刊漫画times|京都芸術大学|マンガコース|女性マンガレーベル|"
    r"楽天ブックス|楽天kobo|メロンブックス|melonbooks|公式サイト|公式アカウント|株式会社|電子書籍|"
    r"新浪财经|ptt網頁版|entergram|kadokawa|takecomic|aonohako-anime|chiramune|fate-go|hololive|"
    r"wikimedia\s+commons|wiktionary|noto\s+emoji|emoji\s+illustrations|stock\s+footage|"
    r"pikbest|shutterstock|istockphoto|pinterest|deviantart|pfps?\.gg|wallpapers?\.com|"
    r"(?:chinese|japanese|korean)\s+to\s+english\s+translation|translate\s+from\s+.*\s+to\s+|"
    r"with\s+deepl|google\s+translat|reverso|(?:bl|romance\s+manga)\s+scene\s+translation|"
    r"anime\s+girl(?:s|ies)?\s+pfp|black\s+and\s+white\s+anime\s+pfp|"
    r"boomplay|music\.yandex|osu\.ppy\.sh|8d\s+audio|слушать\s+онлайн|"
    r"character\s+(?:identification|recognition|identifier)|identify\s+any\s+anime|"
    r"manga\s+(?:panel\s+)?translat(?:or|ion)|translate\s+manga|"
    r"(?:japanese\s+manga|anime\s+character)\s+(?:character\s+dialogue|dialogue|art\s+style|scene)|"
    r"b站评论区|月台上的女人|cosp|fandom)",
    re.I,
)
# Search-engine furniture: result pages, SEO listicles and dictionary templates that
# web engines return regardless of the query image. These arrive with the same weight
# across unrelated queries, so they must be rejected by pattern rather than by exact
# string equality ("Visual search task" used to slip past the phrase "visual search").
SERP_FURNITURE_RE = re.compile(
    r"(?:image\s+search\s+engine|reverse\s+image\s+search|visual\s+search|"
    r"find\s+similar\s+images?|similar\s+images?\s+search|pic\s*detective|"
    r"guru99|mangafreak|tineye|weblio|英和辞書|"
    r"百度知道|求完整漫画|求漫畫|search\s+results\s+for|意味[・·]?読み方|読み方[・·]?表現|"
    r"visualsearch|視覚探索|視覺探索|视觉探索|探し物を見つける|visual\s+studio\s+code|"
    r"build\s+what\s+comes\s+next|psytoolkit|clip\s+studio\s+assets|このキャラ知ってる人教えてください|"
    r"bingビジュアル検索|ビジュアル検索ガイド|漫画なら、?めちゃコミック|easy\s+japanese\s+learn\s+japanese|"
    r"nhk\s*world|nhkワールド|easy\s+japanese|やさしい日本語|"
    r"ビジュアル検索\s*[（(]画像検索[）)]|画像検索[）)]とは|"
    r"無料[・·]?試し読み漫画|认真你就输啦|認真你就輸啦|老司机漫画|老司機漫畫|"
    r"日本語学習におすすめ|japanese\s+vocabulary\s*\(kotoba\)|大鸟可不敢乱转|大鳥可不敢亂轉|"
    r"(?:japanese\s+)?manga\s+(?:erotic\s+scenes?|scene\s+with\s+\w+\s+dialogue|character\s+injury\s+scene|"
    r"comic\s+panels?|face\s+sitting\s+art\s+style|character\s+with\s+))",
    re.I,
)
_SCANLATION_CREDIT_RE = re.compile(
    r"^(?:翻[译譯]|嵌字|修[图圖]|校[对對]|[图圖]源|[扫掃][图圖]|润色|潤色|"
    r"后期|後期|监制|監製|美工|整理|汉化|漢化|个人汉化|個人漢化|转译|轉譯)\s*[:：]",
    re.I,
)
_CREATOR_PREFIX_RE = re.compile(r"^(?:creator|artist|author|member)(?:\(s\))?\s*[:：]\s*(.+)$", re.I)
# Pagination / site-chrome fragments that surface as "titles" in web-engine snippets
_NAV_FRAGMENT_RE = re.compile(
    r"^(?:page\s+\d+\s+(?:of|/)\s+\d+|page\s+\d+|\d+\s+(?:results?|pages?)|"
    r"画像検索|畫像檢索|画像检索|图像检索|圖像檢索|サイト内検索|トップページ|"
    r"コミックDAYS|マンガUP[!！]?|コミックシーモア|めちゃコミック|カドコミ|"
    r"作品検索|作品檢索|作品检索|wikipedia|ウィキペディア|维基百科|維基百科|"
    r"哔哩哔哩|嗶哩嗶哩|acfun弹幕视频网|acfun彈幕視頻網|ヨドバシ\.com)$",
    re.I,
)

GENERIC_BLACKLIST_PHRASES = {
    # Generic gallery/site chrome that web engines return as "titles"
    "hentai",
    "x-ray",
    "galleries",
    "bot crisis",
    "hentai galleries",
    "free hentai manga, doujinshi",
    "unknown",
    "original",
    "illustration",
    "comic",
    "manga",
    "doujinshi",
    "org",
    "com",
    "net",
    "moe",
    "news",
    "page",
    "free",
    "read",
    "girl",
    "fate",
    "will",
    "chan",
    "akuma.moe",
    "hentaienvy",
    "openhenta",
    "openhentai",
    "exhentai.org",
    "e-hentai.org",
    "nhentai",
    "nhentai.net",
    "japanese manga doujinshi",
    "hentai doujinshi",
    "anime character with blue hair and maid outfit",
    "reader susmanga",
    "mods and community",
    "vats おすすめ mod 順",
    "おすすめ mod 順",
    "4 nexus",
    "mod データベース",
    "fallout4 mod データベース",
    "エロムビブログ",
    "ヘンタイ漫画",
    "無料エロ漫画",
    "エロ漫画",
    "エロ同人",
    "工口漫画",
    "工口漫畫",
    "成人漫画",
    "成人漫畫",
    "同人漫画",
    "同人漫畫",
    "同人志",
    "同人誌",
    "全彩漫画",
    "全彩漫畫",
    "个人汉化",
    "個人漢化",
    "无修正",
    "無修正",
    "汉化",
    "漢化",
    "中文",
    "日语",
    "日語",
    "禁漫天堂",
    "禁曼天堂",
    "个人",
    "個人",
    "可是",
    "不过",
    "不過",
    "不过是",
    "不过是",
    "昨天",
    "ero-cluster",
    "hentaipaw",
    "hentaiera",
    "hentaifox",
    "hentairead",
    "hentai2read",
    "tsumino",
    "pururin",
    "simplyhentai",
    "asmhentai",
    "9hentai",
    "3hentai",
    "hentainexus",
    "reddit",
    "yahoo!知恵袋",
    "燃烧吧",
    "燃燒吧",
    "将眼前",
    "將眼前",
    "上次是",
    "超好看",
    "我上次拍",
    "一星期前",
    "我回来了",
    "我回來了",
    "翻译",
    "翻譯",
    "翻译任务",
    "翻譯任務",
    "任务也大多",
    "任务也太多",
    "youtube",
    "pikbest",
    "google",
    "google images",
    "visual search",
    "ヘンタイ",
    "紳士漫",
    "绅士漫",
    "紳士漫畫",
    "绅士漫画",
    "漫画网",
    "漫畫網",
    "ダウンロード",
    "download",
    "comments osu",
    "無料エロ",
    "creator",
    "artist",
    "author",
    "老司机漫画",
    "老司機漫畫",
}
ASCII_STOPWORD_EDGE_RE = re.compile(
    r"^(?:and|at|for|in|of|the|to|with|on|by|from|or)\b|\b(?:and|at|for|in|of|the|to|with|on|by|from|or)$",
    re.I,
)
YANDEX_ENGLISH_NOISE_RE = re.compile(
    r"\b(?:hentai\d*|doujinshi|doujin|manga|mangas|manhwa|manhua|webtoons?|comics?|comic|"
    r"read|online|free|raw|for\s+free|english|chinese|japanese|korean|sub|eng|mtl|"
    r"decensored|uncensored|censored|digital|dl|mosaic|final|"
    r"nhentai|hitomi|e-hentai|exhentai|imhentai|openhentai|openhenta|hentaienvy|akuma|acgmhn|jmcomic|18comic|"
    r"toonfreak|utoon|kaliscan|mangaread|anisearch|anime-planet|telegraph|susmanga|reader|"
    r"recommendations?|light\s+novel|manga\s+like|porncomics?|xxx|mods|community|database|fallout\d*|vats|"
    r"pixiv|twitter|page|pages|chapter|ch\.\d+|vol\.\d+|part\s*\d+|watch|download|gallery|galleries|org|moe|com|net)\b",
    re.I,
)
DOMAIN_ONLY_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,10}$", re.I)
THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
YANDEX_KANA_AUTHOR_TITLE_RE = re.compile(r"^([ぁ-んァ-ヶー]{4,10})([\u4e00-\u9fff].{3,})$")
YANDEX_KANA_SYMM_X_RE = re.compile(r"^([ぁ-んァ-ヶー]{3,10})([ァ-ヶー\u4e00-\u9fff]{2,8})×([ァ-ヶー\u4e00-\u9fff]{2,8})$")
KANA_HYPHEN_RE = re.compile(r"(?<=[\u3040-\u30ff])-(?=[\u3040-\u30ff])")
SPACED_CJK_RE = re.compile(r"(?<=[\u3040-\u30ff\u4e00-\u9fff\u30fc])\s+(?=[\u3040-\u30ff\u4e00-\u9fff\u30fc])")

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
JAPANESE_KANA_RE = re.compile(r"[\u3040-\u30ff]")
DLSITE_RJ_RE = re.compile(r"\b(RJ\d{6,8})\b", re.I)
LEADING_LEADING_BRACKET_RE = re.compile(r"^\s*(?:\([^()]*\)\s*)*\[([^\[\]]+)\]\s*")
TRAILING_BRACKET_RE = re.compile(r"\s*[\[\(【]([^\[\]\(\)【】]*)[\]\)】]\s*$")
ANY_BRACKET_RE = re.compile(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)")
NUMERIC_PUNCT_ONLY_RE = re.compile(r"[\d,.\s%#+\-/]+")
CHAPTER_NOISE_ONLY_RE = re.compile(
    r"(?:chapter|ch\.?|ep\.?|episode|part|vol\.?|bölüm|bolum|cap[ií]tulo|chapitre|глава|часть)\s*[\d.\-]+",
    re.I,
)
UNBRACKETED_DOUJIN_HEAD_RE = re.compile(
    r"^([A-Za-z0-9_.:・\-&]{2,24}|[\u3040-\u30ff\u4e00-\u9fff]{2,12})\s*\(([^()]{2,24})\)\s+(.{3,})$"
)
WEB_TITLE_SPLIT_RE = re.compile(
    r"\s*(?:\||｜|/|—|\+|＋)\s*|(?<=\))\s*[-–]\s*|\s+[-–]\s+|"
    r"(?<![A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff])[:：]\s*|"
    r"\s*[:：](?![A-Za-z0-9\u3040-\u30ff\u4e00-\u9fff])|"
    r"[:：]\s+|\s+[:：]|(?<=[A-Za-z0-9])[:：](?=[\u3040-\u30ff\u4e00-\u9fff])"
)

# Map Japanese shinjitai (not handled by zhconv) to Traditional Chinese before SC/TC conversion
JP_SHINJITAI_TO_TRAD = str.maketrans(
    {
        "桜": "櫻",
        "沢": "澤",
        "黒": "黑",
        "剣": "劍",
        "悪": "惡",
        "変": "變",
        "広": "廣",
        "気": "氣",
        "発": "發",
        "髪": "髮",
        "竜": "龍",
        "姫": "姬",
        "獣": "獸",
        "嬢": "孃",
        "実": "實",
        "楽": "樂",
        "絵": "繪",
        "続": "續",
        "読": "讀",
        "売": "賣",
        "転": "轉",
        "軽": "輕",
        "駅": "驛",
        "駆": "驅",
        "騒": "騷",
        "験": "驗",
        "鉄": "鐵",
        "銭": "錢",
        "録": "錄",
        "闘": "鬥",
        "酔": "醉",
        "釈": "釋",
        "辺": "邊",
        "遅": "遲",
        "黙": "默",
        "齢": "齡",
        "歯": "齒",
        "斎": "齋",
        "斉": "齊",
        "蔵": "藏",
        "薬": "藥",
        "芸": "藝",
        "両": "兩",
        "亜": "亞",
        "仮": "假",
        "伝": "傳",
        "仏": "佛",
        "価": "價",
        "児": "兒",
        "党": "黨",
        "円": "圓",
        "写": "寫",
        "処": "處",
        "労": "勞",
        "勧": "勸",
        "励": "勵",
        "単": "單",
        "厳": "嚴",
        "囲": "圍",
        "図": "圖",
        "団": "團",
        "圧": "壓",
        "塩": "鹽",
        "壊": "壞",
        "声": "聲",
        "奨": "獎",
        "学": "學",
        "対": "對",
        "専": "專",
        "届": "屆",
        "属": "屬",
        "巣": "巢",
        "帰": "歸",
        "庁": "廳",
        "弾": "彈",
        "当": "當",
        "従": "從",
        "徳": "德",
        "応": "應",
        "悩": "惱",
        "惨": "慘",
        "戯": "戲",
        "択": "擇",
        "担": "擔",
        "拠": "據",
        "拡": "擴",
        "挙": "舉",
        "挿": "插",
        "捜": "搜",
        "揺": "搖",
        "摂": "攝",
        "撃": "擊",
        "数": "數",
        "断": "斷",
        "暁": "曉",
        "昼": "晝",
        "暦": "曆",
        "条": "條",
        "栄": "榮",
        "検": "檢",
        "楼": "樓",
        "様": "樣",
        "権": "權",
        "歓": "歡",
        "歳": "歲",
        "残": "殘",
        "殴": "毆",
        "殻": "殼",
        "浅": "淺",
        "浄": "淨",
        "浜": "濱",
        "渋": "澀",
        "渓": "溪",
        "満": "滿",
        "滞": "滯",
        "滝": "瀧",
        "潜": "潛",
        "瀬": "瀨",
        "点": "點",
        "焼": "燒",
        "営": "營",
        "犠": "犧",
        "独": "獨",
        "狭": "狹",
        "猟": "獵",
        "献": "獻",
        "画": "畫",
        "畳": "疊",
        "県": "縣",
        "砕": "碎",
        "礼": "禮",
        "称": "稱",
        "稲": "稻",
        "穂": "穗",
        "穏": "穩",
        "粋": "粹",
        "糸": "絲",
        "経": "經",
        "継": "繼",
        "総": "總",
        "緑": "綠",
        "縁": "緣",
        "縄": "繩",
        "縦": "縱",
        "繊": "纖",
        "缶": "罐",
        "聴": "聽",
        "脳": "腦",
        "臓": "臟",
        "舗": "舖",
        "艶": "豔",
        "茎": "莖",
        "荘": "莊",
        "蛍": "螢",
        "蛮": "蠻",
        "装": "裝",
        "裏": "裡",
        "覚": "覺",
        "覧": "覽",
        "観": "觀",
        "訳": "譯",
        "証": "證",
        "豊": "豐",
        "賛": "贊",
        "辞": "辭",
        "郷": "鄉",
        "醸": "釀",
        "鉱": "礦",
        "鋭": "銳",
        "鋳": "鑄",
        "錬": "鍊",
        "関": "關",
        "陥": "陷",
        "険": "險",
        "隠": "隱",
        "雑": "雜",
        "霊": "靈",
        "静": "靜",
        "頼": "賴",
        "顕": "顯",
        "髄": "髓",
        "鶏": "雞",
        "麦": "麥",
        "麺": "麵",
        "亀": "龜",
    }
)


def normalize_unicode(text: str) -> str:
    """Normalize full-width ASCII/punctuation and collapse whitespace.

    U+301C WAVE DASH is folded to U+FF5E first: NFKC leaves U+301C alone, but
    JM's index stores the fullwidth tilde, and its search is a literal substring
    match. A title scraped from a JP page therefore returned zero rows.
    """
    norm = unicodedata.normalize("NFKC", (text or "").replace("\u301c", "\uff5e"))
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm


def _is_noise_bracket(content: str) -> bool:
    clean = normalize_unicode(content).strip()
    if not clean:
        return True
    for pat in NOISE_TAG_PATTERNS:
        if pat.search(clean):
            return True
    return False


def _has_unbalanced_brackets(text: str) -> bool:
    return (
        text.count("(") != text.count(")")
        or text.count("[") != text.count("]")
        or text.count("【") != text.count("】")
    )


# 'user on X: "RT @handle: <real title>' — attribution furniture around the real title
_SOCIAL_ATTRIBUTION_RE = re.compile(
    r'^[^\s:：]{1,32}\s+on\s+(?:X|Twitter)\s*[:：]\s*"?\s*(?:RT\s+@[A-Za-z0-9_]{1,20}\s*[:：]\s*"?\s*)?',
    re.I,
)
# Gallery site breadcrumbs appended by Google Lens/Bing ("... » nhentai", "... » hitomi")
_SITE_BREADCRUMB_SUFFIX_RE = re.compile(
    r"\s*[»«]\s*(?:nhentai|hitomi|e-?hentai|exhentai|imhentai|hentai[a-z0-9-]*|doujin[a-z0-9-]*)(?:\.[a-z]{2,6})?.*$",
    re.I,
)
# nHentai bilingual title separator U+4E28 ('丨') ONLY at a Latin <-> CJK/kana boundary.
# Never split CJK-to-CJK so normal Chinese titles containing '丨' stay intact.
_CROSS_SCRIPT_GUN_SPLIT_RE = re.compile(
    r"(?<=[A-Za-z0-9])\s*\u4e28\s*(?=[\u3040-\u30ff\u4e00-\u9fff])"
    r"|(?<=[\u3040-\u30ff\u4e00-\u9fff])\s*\u4e28\s*(?=[A-Za-z0-9])"
)


def _repair_truncated_brackets(text: str) -> str:
    """Repair search-snippet titles truncated at left or right bracket boundaries."""
    out = re.sub(r"(?:\.\.\.|…)+$", "", normalize_unicode(text)).strip()
    if not out:
        return ""

    # Strip left-edge orphan ')' (e.g. 'C96) [Circle (Author)] Title')
    fc_paren = out.find(")")
    fo_paren = out.find("(")
    if fc_paren != -1 and (fo_paren == -1 or fc_paren < fo_paren) and fc_paren < 28:
        out = out[fc_paren + 1 :].strip()

    # Strip or restore left-edge orphan ']' / '】' (e.g. 'ScanGroup] ...' or 'HIGH:LAND (Author)] Title')
    for open_ch, close_ch in (("[", "]"), ("【", "】")):
        fc = out.find(close_ch)
        fo = out.find(open_ch)
        if fc != -1 and (fo == -1 or fc < fo):
            prefix = out[:fc].strip()
            rest = out[fc + 1 :].strip()
            if (
                close_ch == "]"
                and re.match(r"^[^()\[\]]+\([^()]+\)$", prefix)
                and not _is_noise_bracket(prefix)
            ):
                out = f"[{prefix}] {rest}".strip()
            else:
                out = rest

    # Strip right-edge unclosed '(', '[', '【' truncated by search snippets
    while _has_unbalanced_brackets(out):
        cut_idx = -1
        for o_ch, c_ch in (("(", ")"), ("[", "]"), ("【", "】")):
            if out.count(o_ch) > out.count(c_ch):
                pos = out.rfind(o_ch)
                if pos > cut_idx:
                    cut_idx = pos
        if cut_idx >= 0:
            out = out[:cut_idx].strip(" -–—~·•")
        else:
            break

    out = _SOCIAL_ATTRIBUTION_RE.sub("", out).strip()
    return out


def _dedupe_repeated_segment(seg: str) -> str:
    """Collapse a segment that is just the same text repeated ("X.X", "X X").

    JM matches literal substrings, so a doubled title becomes an unsearchable string
    even though the single copy would hit. Seen on scraped captions that repeat the
    work name around a separator. Only exact repetition is collapsed, so ordinary
    titles that merely contain a separator are untouched.
    """
    s = (seg or "").strip()
    if len(s) < 6:
        return s
    for sep in (".", "．", "·", " ", "-", "–"):
        parts = [p.strip() for p in s.split(sep) if p.strip()]
        if len(parts) >= 2 and len(set(parts)) == 1:
            return parts[0]
    return s


def _is_broken_fragment(text: str) -> bool:
    if not text or len(text) < 2 or text.isdigit():
        return True
    if NUMERIC_PUNCT_ONLY_RE.fullmatch(text):
        return True
    if CHAPTER_NOISE_ONLY_RE.fullmatch(text.strip()):
        return True
    if _SCANLATION_CREDIT_RE.match(text.strip()):
        return True
    if text.count('"') % 2 != 0:
        return True
    if THAI_RE.search(text):
        return True
    if DOMAIN_ONLY_RE.match(text.strip()):
        return True
    if all(ch in "~～-_*·•.,!?()[]【】 " for ch in text):
        return True
    if text.endswith(("...", "…", "(", "[", "【", "-", "–", "—")):
        return True
    if _has_unbalanced_brackets(text):
        return True
    lowered = text.lower()
    if lowered in GENERIC_BLACKLIST_PHRASES:
        return True
    # Blacklist phrases also arrive padded with extra words; only long phrases are
    # safe to prefix-match, short ones ("hentai") would eat real titles.
    if any(lowered.startswith(p) for p in GENERIC_BLACKLIST_PHRASES if len(p) >= 8):
        return True
    if SERP_FURNITURE_RE.search(text):
        return True
    if text.isascii() and ASCII_STOPWORD_EDGE_RE.search(text.strip()):
        return True
    return False


def strip_doujin_brackets(raw_title: str) -> tuple[str, str, str]:
    """
    Parse a doujinshi/gallery title into (circle, author, clean_title).
    Example: '(C103) [Circle (Author)] Title | 漢化標題 [XX漢化組] [DL版]'
      -> circle='Circle', author='Author', clean_title='Title | 漢化標題'
    """
    text = normalize_unicode(raw_title)
    if not text:
        return "", "", ""

    circle = ""
    author = ""

    text = re.sub(r"^\((?:c\d{2,3}|comic\d*[^)]*|comitia[^)]*|ff\d+[^)]*|例大祭[^)]*)\)\s*", "", text, flags=re.I)

    m_lead = LEADING_LEADING_BRACKET_RE.match(text)
    if m_lead:
        inside = m_lead.group(1).strip()
        if not _is_noise_bracket(inside):
            paren = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", inside)
            if paren:
                circle = paren.group(1).strip()
                author = paren.group(2).strip()
            else:
                author = inside
            text = text[m_lead.end():].strip()

    while True:
        m_tail = TRAILING_BRACKET_RE.search(text)
        if not m_tail:
            break
        inner = m_tail.group(1).strip()
        if _is_noise_bracket(inner) or len(inner) <= 2 or inner.lower() in (author.lower(), circle.lower()):
            text = text[: m_tail.start()].strip()
        elif re.match(r"^(?:rj|vj|bj)?\d+$", inner, re.I) or re.match(r"^\d+p$", inner, re.I):
            text = text[: m_tail.start()].strip()
        elif not author and 2 <= len(inner) <= 24 and not all(ch in "~～-_* " for ch in inner):
            paren = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", inner)
            if paren:
                circle = paren.group(1).strip()
                author = paren.group(2).strip()
            else:
                author = inner
            text = text[: m_tail.start()].strip()
        else:
            break

    text = re.sub(r"^(?:【[^】]*(?:漢化|汉化|翻譯|翻译|無修|无修|個人|个人|機翻|机翻|全彩)[^】]*】\s*)+", "", text)
    text = re.sub(r"^(?:\[[^\]]*(?:漢化|汉化|翻譯|翻译|無修|无修|個人|个人|機翻|机翻|全彩)[^\]]*\]\s*)+", "", text)

    return circle, author, text.strip(" -–—~")


def split_dual_titles(clean_title: str) -> list[str]:
    """Split bilingual titles separated by '|' or '｜' into distinct searchable titles."""
    if not clean_title:
        return []
    parts = re.split(r"\s*[|｜]\s*", clean_title)
    results: list[str] = []
    for part in parts:
        p = part.strip()
        p = re.sub(r"\s*[\[\(【][^\]\)】]*(?:漢化|汉化|無修|无修|dl版|digital|chinese|english)[^\]\)】]*[\]\)】]\s*$", "", p, flags=re.I).strip()
        if len(p) >= 2 and p not in results:
            results.append(p)
    return results


def strip_all_brackets_for_compare(text: str) -> str:
    """Clean a candidate JM or upstream title for fuzzy comparison."""
    _, _, base = strip_doujin_brackets(text)
    cleaned = ANY_BRACKET_RE.sub(" ", base)
    cleaned = re.sub(r"[|｜/\\]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def clean_yandex_typed_segments(raw_title: str) -> list[tuple[str, str]]:
    """
    Normalize Yandex SEO titles with spaced CJK/Japanese characters and return
    [(segment, inferred_kind)] where inferred_kind is 'author', 'circle', or 'title'.
    """
    text = _repair_truncated_brackets((raw_title or "").replace("\xa0", " "))
    if not text:
        return []

    typed: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _push(val: str, kind: str) -> None:
        v = val.strip(" -–—.,!?~·•+")
        if _is_broken_fragment(v):
            return
        if v.lower() in {"hentai", "doujinshi", "manga", "comic", "unknown", "original"}:
            return
        key = (v.casefold(), kind)
        if key not in seen and all(existing_v.casefold() != v.casefold() for existing_v, _ in typed):
            seen.add(key)
            typed.append((v, kind))

    circle, author, unbracketed = strip_doujin_brackets(text)
    if author:
        _push(SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", author)), "author")
    if circle:
        _push(SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", circle)), "circle")

    work = unbracketed or text
    work = re.sub(r"第\s*\d+\s*[頁页话話]\s*[-–—:\s]*", "", work).rstrip(" +")
    work = YANDEX_ENGLISH_NOISE_RE.sub(" | ", work)
    chunks = re.split(r"\s*(?:\||｜|–|—|：|\s-\s|&amp;|&)\s*|(?<!\w):\s*|\s*:(?!\w)", work)

    for chunk in chunks:
        c = chunk.strip(" -–—.,!?~·•+")
        if not c:
            continue
        c = KANA_HYPHEN_RE.sub("ー", c)
        c = SPACED_CJK_RE.sub("", c)
        c = re.sub(r"\s*×\s*", "×", c)
        c = YANDEX_CJK_SEO_SUFFIX_RE.sub("", c).strip()
        if _is_broken_fragment(c):
            continue

        # Handle unbracketed 'Circle (Author) Title (Parody)' headers common in Yandex snippets
        m_unbr = UNBRACKETED_DOUJIN_HEAD_RE.match(c)
        if m_unbr:
            g_circle, g_author, g_rest = m_unbr.group(1).strip(), m_unbr.group(2).strip(), m_unbr.group(3).strip()
            if (
                not _is_noise_bracket(g_circle)
                and not _is_noise_bracket(g_author)
                and not re.fullmatch(r"[\d\s.\-]+", g_author)
                and not re.match(r"^C\d{2,3}$", g_author, re.I)
            ):
                _push(g_circle, "circle")
                _push(g_author, "author")
                clean_rest = re.sub(r"(?:\s*\([^()]{1,40}\))+\s*$", "", g_rest).strip(" -–—~")
                title_part = clean_rest or g_rest
                m_bi = re.match(
                    r"^([A-Za-z0-9'._-]+(?:\s+[A-Za-z0-9'._-]+){0,5})\s+([\u3040-\u30ff\u4e00-\u9fff].{2,})$",
                    title_part,
                )
                if m_bi and not _is_noise_bracket(m_bi.group(2)):
                    _push(m_bi.group(2), "title")
                    if len(m_bi.group(1)) >= 5:
                        _push(m_bi.group(1), "title")
                else:
                    _push(title_part, "title")
                continue

        sub_tokens = [tok.strip() for tok in c.split(" ") if len(tok.strip()) >= 2]
        if len(sub_tokens) >= 2 and all((CJK_RE.search(t) or JAPANESE_KANA_RE.search(t)) for t in sub_tokens):
            for tok in sub_tokens:
                tok = YANDEX_CJK_SEO_SUFFIX_RE.sub("", tok).strip()
                if len(tok) >= 2:
                    kind = "author" if (len(sub_tokens) == 2 and tok == sub_tokens[0] and not CJK_RE.search(tok) and JAPANESE_KANA_RE.search(tok) and 3 <= len(tok) <= 10) else "title"
                    _push(tok, kind)
        else:
            m_symm_x = YANDEX_KANA_SYMM_X_RE.match(c)
            m_kana_split = YANDEX_KANA_AUTHOR_TITLE_RE.match(c)
            m_bi_c = re.match(
                r"^([A-Za-z0-9'._-]+(?:\s+[A-Za-z0-9'._-]+){0,5})\s+([\u3040-\u30ff\u4e00-\u9fff].{2,})$",
                c,
            )
            if m_symm_x and m_symm_x.group(2) == m_symm_x.group(3):
                _push(m_symm_x.group(1), "author")
                _push(f"{m_symm_x.group(2)}×{m_symm_x.group(3)}", "title")
            elif m_kana_split:
                _push(m_kana_split.group(1), "author")
                _push(m_kana_split.group(2), "title")
            elif m_bi_c and not _is_noise_bracket(m_bi_c.group(2)):
                _push(m_bi_c.group(2), "title")
                if len(m_bi_c.group(1)) >= 5:
                    _push(m_bi_c.group(1), "title")
            else:
                _push(c, "title")
                no_ep = re.sub(r"(?:\(\d{1,2}\)|\s+\d{1,2})$", "", c).strip(" -–—~")
                if no_ep and no_ep != c and len(no_ep) >= 4:
                    _push(no_ep, "title")

    return typed


def clean_yandex_segments(raw_title: str) -> list[str]:
    """Return cleaned Yandex title/author strings."""
    return [seg for seg, _ in clean_yandex_typed_segments(raw_title)]


def _extract_domain(hit: UpstreamHit) -> str:
    if hit.url:
        try:
            host = (urlparse(hit.url).hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            if host:
                return host
        except Exception:
            pass
    return (hit.source_site or hit.url or "unknown").lower()


def _yandex_rank_decay(rank: int) -> float:
    if rank == 0:
        return 1.35
    if rank == 1:
        return 1.25
    if rank == 2:
        return 1.15
    if rank == 3:
        return 1.00
    if rank == 4:
        return 0.90
    if 5 <= rank <= 7:
        return 0.65
    if 8 <= rank <= 11:
        return 0.38
    return 0.0


def normalize_jp_kanji(text: str) -> str:
    """Convert Japanese shinjitai kanji to traditional forms before SC/TC normalization."""
    return (text or "").translate(JP_SHINJITAI_TO_TRAD)


def to_simplified(text: str) -> str:
    return convert(normalize_jp_kanji(normalize_unicode(text)), "zh-cn")


def to_traditional(text: str) -> str:
    return convert(normalize_jp_kanji(normalize_unicode(text)), "zh-tw")


def _engine_base_weight(hit: UpstreamHit) -> float:
    sim = hit.similarity if hit.similarity is not None else 75.0
    if hit.engine == "google_lens":
        return 1.22
    if hit.engine == "vlm":
        if (hit.extra or {}).get("vlm_synthesized"):
            return 0.92 if sim >= 88 else 0.78
        return 0.85 if sim >= 88 else 0.75
    if hit.engine == "ehentai":
        return 1.35
    if hit.engine == "bing":
        return 1.05
    if hit.engine == "yandex":
        return 1.0
    if hit.engine == "wd14":
        if (hit.extra or {}).get("tags_only"):
            return 0.0
        return 0.86 if sim >= 60 else 0.76
    if hit.engine == "animetrace":
        if (hit.extra or {}).get("not_confident") or sim < 70:
            return 0.0
        return 0.82
    if hit.engine == "ocr":
        return 1.18 if sim >= 88 else 0.95
    if hit.engine == "baidu":
        return 0.90
    if hit.engine == "saucenao":
        if sim >= 85:
            return 1.40
        if sim >= 70:
            return 1.15
        if sim >= 55:
            return 0.85
        return 0.0
    if hit.engine == "iqdb":
        return 0.72 if sim >= 60 else 0.0
    if hit.engine == "ascii2d":
        return 0.90
    return 0.65


def extract_clues_from_hits(hits: Iterable[UpstreamHit], max_auto_queries: int = 6) -> tuple[list[ExtractedClue], list[ExtractedClue]]:
    """
    Distill high-signal search clues from upstream engine hits.
    Returns (auto_queries, all_clues).
    """
    hits_list = list(hits)
    clue_map: dict[str, ExtractedClue] = {}
    norm_engines: dict[str, set[str]] = defaultdict(set)

    # Track Yandex segment consensus across distinct domains weighted by rank decay
    yandex_domain_best: dict[str, dict[str, float]] = defaultdict(dict)
    yandex_parsed_hits: list[tuple[int, str, float, list[tuple[str, str]]]] = []

    y_rank = 0
    for hit in hits_list:
        if hit.engine != "yandex":
            continue
        decay = _yandex_rank_decay(y_rank)
        domain = _extract_domain(hit)
        if decay <= 0.0:
            y_rank += 1
            continue

        typed_segs = clean_yandex_typed_segments(hit.title)
        # Also mine clean bracketed/CJK clues from Yandex description snippet
        desc = str((hit.extra or {}).get("content") or "").strip()
        if desc and len(desc) <= 220:
            c_desc, a_desc, clean_desc = strip_doujin_brackets(desc)
            if a_desc:
                typed_segs.append((SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", a_desc)), "author"))
            if c_desc:
                typed_segs.append((SPACED_CJK_RE.sub("", KANA_HYPHEN_RE.sub("ー", c_desc)), "circle"))
            if clean_desc != desc:
                for seg, k in clean_yandex_typed_segments(clean_desc):
                    if len(seg) >= 3:
                        typed_segs.append((seg, k))

        # Deduplicate per hit before accumulating across domains
        dedup_hit_segs: list[tuple[str, str]] = []
        seen_in_hit: set[str] = set()
        for seg, kind in typed_segs:
            cf = seg.casefold()
            if cf in seen_in_hit:
                continue
            seen_in_hit.add(cf)
            dedup_hit_segs.append((seg, kind))
            prev = yandex_domain_best[cf].get(domain, 0.0)
            if decay > prev:
                yandex_domain_best[cf][domain] = decay

        yandex_parsed_hits.append((y_rank, domain, decay, dedup_hit_segs))
        y_rank += 1

    def _add_clue(
        query: str,
        kind: str,
        weight: float,
        source_engine: str,
        label: str,
        counts_for_consensus: bool = True,
    ) -> None:
        q = normalize_unicode(query)
        # Leading 【marker】 blocks and opening quotes are page furniture from news
        # feeds and social posts ("【漫画】Title", "【新連載開始!】 「Title"). Keeping
        # them turns a one-hit search into eighty irrelevant hits.
        stripped = re.sub(r"^\s*(?:【[^】]{1,24}】\s*)+", "", q).strip()
        stripped = stripped.lstrip("「『\"' “”‘’「」『』").strip()
        if stripped and len(stripped) >= 2:
            q = stripped
        # Chinese news titles append a passive clause ("<work> 被丢到异世界 01").
        # Catalogues index the bare work name, so the trailing clause turns a
        # one-hit search into eighty unrelated ones.
        if CJK_RE.search(q) and len(q) >= 12:
            _passive = re.search(r"[被將将遭讓让]", q)
            if _passive and _passive.start() >= 4:
                _head = q[:_passive.start()].strip(" 　-–—~")
                if len(_head) >= 4:
                    q = _head
        if _is_broken_fragment(q):
            return
        if q.lower() in GENERIC_BLACKLIST_PHRASES:
            return
        if _NAV_FRAGMENT_RE.match(q):
            return
        if counts_for_consensus and weight >= 0.72 and kind not in ("title_tw", "title_cn") and source_engine:
            nk = to_simplified(q).casefold()
            if nk:
                norm_engines[nk].add(source_engine)
        key = q.casefold()
        existing = clue_map.get(key)
        if existing is None or weight > existing.weight:
            clue_map[key] = ExtractedClue(
                query=q,
                kind=kind,  # type: ignore[arg-type]
                weight=round(weight, 3),
                source_engine=source_engine,
                label=label,
            )

    # Process Yandex hits with distinct-domain consensus + rank decay
    for y_rank, _, decay, segs in yandex_parsed_hits:
        for idx, (seg, kind) in enumerate(segs):
            cf = seg.casefold()
            dom_scores = yandex_domain_best.get(cf, {})
            dom_count = len(dom_scores)

            # Drop unrepeated long English fragments (likely SEO noise)
            if not (CJK_RE.search(seg) or JAPANESE_KANA_RE.search(seg)) and len(seg) > 28 and dom_count < 2:
                continue

            if dom_count >= 3:
                consensus_mult = 1.45
            elif dom_count == 2:
                consensus_mult = 1.28
            elif y_rank <= 1:
                consensus_mult = 0.84
            elif y_rank <= 4:
                consensus_mult = 0.70
            else:
                consensus_mult = 0.55

            seg_w = decay * consensus_mult * (1.0 if idx == 0 else 0.96)
            if CJK_RE.search(seg) or JAPANESE_KANA_RE.search(seg):
                seg_w *= 1.1
            elif kind in ("author", "circle") and seg.isascii():
                seg_w *= 0.82
            # A title seen on a single domain has no cross-site corroboration; it is
            # usually whatever page Yandex happened to rank first, and it must not
            # outrank a corroborated clue from another engine.
            if dom_count == 1 and kind == "title":
                seg_w *= 0.70

            label = "Yandex 画师线索" if kind == "author" else ("Yandex 社团线索" if kind == "circle" else ("Yandex 共识线索" if dom_count >= 2 else "Yandex 标题"))
            if kind == "title" and (len(seg) < 3 or (seg.isascii() and " " not in seg and len(seg) < 5)):
                continue
            _add_clue(seg, kind, seg_w, "yandex", label)

            if kind == "title" and "-" in seg:
                sub_y = re.split(r"\s*[-—～]\s*", seg)
                if len(sub_y) > 1 and len(sub_y[0].strip()) >= 4 and len(sub_y[1].strip()) >= 3:
                    main_seg = sub_y[0].strip()
                    if not _is_broken_fragment(main_seg):
                        _add_clue(main_seg, "title", seg_w * 0.94, "yandex", "Yandex 主标题")

            if kind == "title" and CJK_RE.search(seg):
                tw = to_traditional(seg)
                cn = to_simplified(seg)
                if tw != seg:
                    _add_clue(tw, "title_tw", seg_w * 0.97, "yandex", "繁体变体")
                if cn != seg and cn != tw:
                    _add_clue(cn, "title_cn", seg_w * 0.93, "yandex", "简体变体")

    # Process OCR hits with explicit title/entity priority
    for hit in hits_list:
        if hit.engine != "ocr":
            continue
        base_w = _engine_base_weight(hit)
        raw_t = (hit.title or "").strip()
        author_norm = (hit.author or "").strip().casefold()
        if raw_t and not _is_broken_fragment(raw_t) and raw_t.casefold() != author_norm:
            label = "OCR 标题识别" if (hit.similarity or 0) >= 88 else "OCR 画面台词"
            _add_clue(raw_t, "title", base_w, "ocr", label)
            if CJK_RE.search(raw_t) and " " not in raw_t:
                tw = to_traditional(raw_t)
                cn = to_simplified(raw_t)
                if tw != raw_t:
                    _add_clue(tw, "title_tw", base_w * 0.98, "ocr", "OCR 繁体")
                if cn != raw_t and cn != tw:
                    _add_clue(cn, "title_cn", base_w * 0.94, "ocr", "OCR 简体")
        if hit.author and not _is_broken_fragment(hit.author):
            _add_clue(hit.author, "author", base_w * 0.95, "ocr", "OCR 画师")
        if hit.circle and hit.circle != hit.author and not _is_broken_fragment(hit.circle):
            _add_clue(hit.circle, "circle", base_w * 0.85, "ocr", "OCR 社团")

    # Process SauceNAO / E-Hentai / ASCII2D / IQDB / Google Lens / Bing / Baidu / VLM hits
    web_rank_map: dict[str, int] = {"google_lens": 0, "bing": 0, "baidu": 0}
    eh_direct_rank = 0
    for hit in hits_list:
        if hit.engine in ("yandex", "ocr"):
            continue
        base_w = _engine_base_weight(hit)
        if base_w <= 0.0:
            continue
        is_vlm_synth = hit.engine == "vlm" and bool((hit.extra or {}).get("vlm_synthesized"))

        if hit.engine == "ehentai":
            if (hit.source_site or "").startswith("跨站"):
                # Cross-site metadata resolution returns same-artist neighbours rather
                # than the matched work itself. Bring it down to peer level with the
                # other engines instead of letting it hold absolute priority over every
                # corroborated clue.
                base_w *= 0.85
            else:
                eh_mult = (1.0, 0.86, 0.74, 0.64, 0.55)[eh_direct_rank] if eh_direct_rank < 5 else 0.48
                eh_direct_rank += 1
                base_w *= eh_mult

        # Author/circle names are entities parsed out of the snippet, not the snippet
        # itself: a creator named in the 6th result is no less reliable than one named
        # in the 1st, so they skip the position decay applied to titles below.
        base_w_for_author = base_w

        is_web_eng = hit.engine in web_rank_map
        if is_web_eng:
            wr = web_rank_map[hit.engine]
            max_wr = 10 if hit.engine == "google_lens" else 6
            raw_for_noise = f"{hit.title} {hit.url} {hit.source_site}"
            if WEB_PUBLISHER_NOISE_RE.search(raw_for_noise) or wr >= max_wr:
                continue
            mult_table = (1.0, 0.96, 0.92, 0.84, 0.76, 0.70) if hit.engine == "google_lens" else (1.0, 0.90, 0.80, 0.62, 0.56)
            base_w *= mult_table[min(wr, len(mult_table) - 1)]

        raw_candidates: list[str] = []
        if hit.title_jp:
            raw_candidates.append(hit.title_jp)
        if hit.title and hit.title != hit.title_jp:
            raw_candidates.append(hit.title)
        eng_name = str(hit.extra.get("eng_name") or "").strip() if hit.extra else ""
        if eng_name and eng_name not in raw_candidates:
            raw_candidates.append(eng_name)

        parsed_authors: list[str] = []
        parsed_circles: list[str] = []

        def _collect_creator(target: list[str], val: str) -> None:
            v = normalize_unicode(val).strip()
            if v and not _is_broken_fragment(v) and all(existing.casefold() != v.casefold() for existing in target):
                target.append(v)

        _collect_creator(parsed_authors, hit.author)
        _collect_creator(parsed_circles, hit.circle)

        clean_titles: list[str] = []
        lat_author_found = False
        if is_web_eng:
            for raw_title in raw_candidates:
                repaired = _repair_truncated_brackets(raw_title)
                if not repaired:
                    continue
                # Extract Latin creator handle only before explicit creator markers (avoid Free/Read/NEWS)
                for lat in re.findall(r"\b([A-Za-z][A-Za-z0-9_-]{2,20})\s*(?:大佬|先生|老师|老師|画师|畫師|作品)", repaired):
                    _add_clue(lat, "author", base_w * 0.98, hit.engine, f"{hit.engine} 画师线索")
                    lat_author_found = True
                # Scraped captions often name the creator as "はまじあき先生" with no
                # explicit marker. Without this the handle stays glued to the title and
                # the real author is never searchable. Require adjacency (no space) so
                # "ブルアカ 先生" does not yield "ブルアカ" as a creator.
                for cjk_a in re.findall(r"([\u3040-\u30ff\u4e00-\u9fff]{2,12})(?:先生|老师|老師)(?=$|[\s|｜,，])", repaired):
                    if not _is_broken_fragment(cjk_a) and not _is_noise_bracket(cjk_a):
                        _collect_creator(parsed_authors, cjk_a)
                for jp_a in re.findall(r"(?:作者|画师|畫師)\s*[:：]\s*([^\s|,，/｜\[\]()【】#]{2,20})", repaired):
                    if not _is_broken_fragment(jp_a) and not _is_noise_bracket(jp_a):
                        _collect_creator(parsed_authors, jp_a)

                # Gallery pages glue components with underscores ("Author_Name_作品名").
                # WEB_TITLE_SPLIT_RE does not split on them, so the whole thing became a
                # single token that JM could never match; replacing with spaces lets the
                # real title surface as its own segment.
                work_str = re.sub(r"_+", " ", repaired)
                work_str = _SITE_BREADCRUMB_SUFFIX_RE.sub("", work_str).strip()
                if re.match(r"^\s*(?:\([^)]*\)\s*)?[\[\(【]", work_str):
                    c_b, a_b, clean_b = strip_doujin_brackets(work_str)
                    _collect_creator(parsed_circles, c_b)
                    _collect_creator(parsed_authors, a_b)
                    if clean_b:
                        work_str = clean_b

                raw_segs = [
                    part
                    for piece in WEB_TITLE_SPLIT_RE.split(work_str)
                    for part in _CROSS_SCRIPT_GUN_SPLIT_RE.split(piece)
                ]
                for seg in raw_segs:
                    seg = re.sub(
                        r"^(?:[a-z0-9-]+\.[a-z]{2,8}|X|Bilibili|pixiv|HentaiPaw|HentaiEra|HentaiFox|"
                        r"IMHentai|HentaiRead|Hentai2Read|Tsumino|Pururin|SimplyHentai|ERO-CLUSTER|"
                        r"AsmHentai|9Hentai|3Hentai|HentaiNexus|Reddit|Yahoo!知恵袋)\s+",
                        "",
                        seg,
                        flags=re.I,
                    ).strip()
                    seg = re.sub(r"^[A-Za-z0-9_.-]{3,24}\s+(?=[\u3040-\u30ff\u4e00-\u9fff])", "", seg).strip()
                    seg = re.sub(r"\b[A-Za-z][A-Za-z0-9_-]{2,20}\s*(?:大佬|先生|老师|老師|画师|畫師|作品).*$", "", seg).strip()
                    seg = YANDEX_CJK_SEO_SUFFIX_RE.sub("", seg).strip(" -–—.,!?~·•\"'「」『』")
                    seg = _dedupe_repeated_segment(seg)
                    if re.match(r"^\s*(?:\([^)]*\)\s*)?[\[\(【]", seg):
                        c_s, a_s, clean_s = strip_doujin_brackets(seg)
                        _collect_creator(parsed_circles, c_s)
                        _collect_creator(parsed_authors, a_s)
                        if clean_s:
                            seg = clean_s.strip(" -–—.,!?~·•\"'「」『』")

                    core_no_paren = re.sub(r"(?:\s*\([^()]{1,40}\))+\s*$", "", seg).strip(" -–—~")
                    candidates_seg = [core_no_paren] if (core_no_paren and core_no_paren != seg and len(core_no_paren) >= 3) else [seg]
                    for item_seg in candidates_seg:
                        if (
                            item_seg
                            and len(item_seg) >= 3
                            and not (item_seg.isascii() and " " not in item_seg and len(item_seg) < 5)
                            and item_seg.lower() not in GENERIC_BLACKLIST_PHRASES
                            and not _is_broken_fragment(item_seg)
                            and item_seg not in clean_titles
                        ):
                            clean_titles.append(item_seg)

            if clean_titles or parsed_authors or parsed_circles or lat_author_found:
                web_rank_map[hit.engine] += 1
        else:
            for raw_title in raw_candidates:
                if hit.engine == "iqdb" and "匹配" in raw_title:
                    continue
                m_cr = _CREATOR_PREFIX_RE.match(raw_title.strip())
                if m_cr:
                    _collect_creator(parsed_authors, m_cr.group(1).strip())
                    continue
                circle, author, clean = strip_doujin_brackets(raw_title)
                _collect_creator(parsed_circles, circle)
                _collect_creator(parsed_authors, author)

                for part in split_dual_titles(clean):
                    core_no_paren = re.sub(r"(?:\s*\([^()]{1,40}\))+\s*$", "", part).strip(" -–—~")
                    if (
                        core_no_paren
                        and core_no_paren != part
                        and len(core_no_paren) >= 3
                        and not _is_broken_fragment(core_no_paren)
                    ):
                        if core_no_paren not in clean_titles:
                            clean_titles.append(core_no_paren)
                        keep_full = not (
                            len(core_no_paren) >= 4
                            and (CJK_RE.search(core_no_paren) or JAPANESE_KANA_RE.search(core_no_paren) or " " in core_no_paren)
                        )
                        if keep_full and part not in clean_titles:
                            clean_titles.append(part)
                    elif part not in clean_titles:
                        clean_titles.append(part)

        parsed_authors.sort(key=lambda a: (0 if (CJK_RE.search(a) or JAPANESE_KANA_RE.search(a)) else 1, -len(a)))
        parsed_circles.sort(
            key=lambda c: (
                0 if (CJK_RE.search(c) or JAPANESE_KANA_RE.search(c)) else (1 if any(ch in c for ch in ":・-_") else 2),
                -len(c),
            )
        )

        for idx, t in enumerate(clean_titles):
            if hit.author and t.casefold() == hit.author.strip().casefold() and not hit.title_jp:
                continue
            title_w = base_w * (1.0 if idx == 0 else 0.92)
            if CJK_RE.search(t) or JAPANESE_KANA_RE.search(t):
                title_w *= 1.08
            _add_clue(t, "title", title_w, hit.engine, "核心书名", counts_for_consensus=not is_vlm_synth)

            if CJK_RE.search(t):
                tw = to_traditional(t)
                cn = to_simplified(t)
                if tw != t:
                    _add_clue(tw, "title_tw", title_w * 0.98, hit.engine, "繁体变体", counts_for_consensus=not is_vlm_synth)
                if cn != t and cn != tw:
                    _add_clue(cn, "title_cn", title_w * 0.94, hit.engine, "简体变体", counts_for_consensus=not is_vlm_synth)

            sub_split = re.split(r"\s*[-:~—～]\s*", t)
            if len(sub_split) > 1 and len(sub_split[0].strip()) >= 4:
                _add_clue(sub_split[0].strip(), "title", title_w * 0.92, hit.engine, "主标题片段", counts_for_consensus=not is_vlm_synth)

        # Extract DLsite RJ work codes from URLs or title text
        rj_seen: set[str] = set()
        for src_text in [hit.url, *hit.ext_urls, *raw_candidates]:
            for rj in DLSITE_RJ_RE.findall(src_text or ""):
                rj_up = rj.upper()
                if rj_up not in rj_seen:
                    rj_seen.add(rj_up)
                    _add_clue(rj_up, "title", base_w * 0.92, hit.engine, "DLsite 作品号", counts_for_consensus=not is_vlm_synth)

        has_cjk_author = any(CJK_RE.search(a) or JAPANESE_KANA_RE.search(a) for a in parsed_authors)
        for p_author in parsed_authors:
            is_cjk_a = bool(CJK_RE.search(p_author) or JAPANESE_KANA_RE.search(p_author))
            author_w = base_w_for_author * (0.94 if is_cjk_a else (0.76 if has_cjk_author else 0.82))
            _add_clue(p_author, "author", author_w, hit.engine, "画师", counts_for_consensus=not is_vlm_synth)

        if parsed_authors and clean_titles:
            short_t = clean_titles[0]
            if len(short_t) <= 24 and short_t.casefold() != parsed_authors[0].casefold():
                _add_clue(f"{parsed_authors[0]} {short_t}", "author_title", base_w * 0.86, hit.engine, "画师+书名", counts_for_consensus=not is_vlm_synth)

        author_cf_set = {a.casefold() for a in parsed_authors}
        has_exact_circle = any(
            CJK_RE.search(c) or JAPANESE_KANA_RE.search(c) or any(ch in c for ch in ":・-_")
            for c in parsed_circles
        )
        for p_circle in parsed_circles:
            if p_circle.casefold() in author_cf_set:
                continue
            is_exact_c = bool(CJK_RE.search(p_circle) or JAPANESE_KANA_RE.search(p_circle) or any(ch in p_circle for ch in ":・-_"))
            circle_w = base_w * (0.84 if is_exact_c else (0.65 if has_exact_circle else 0.72))
            _add_clue(p_circle, "circle", circle_w, hit.engine, "社团", counts_for_consensus=not is_vlm_synth)

        # Consume material / series_cn / characters for character-driven & doujin parody recall
        mat_raw = normalize_unicode(hit.material or "").strip()
        mat_clean = "" if (not mat_raw or mat_raw.lower() in {"original", "オリジナル", "unknown"} or _is_broken_fragment(mat_raw)) else mat_raw
        series_cn_raw = normalize_unicode(str((hit.extra or {}).get("series_cn") or "")).strip()
        series_cn_clean = (
            ""
            if (
                not series_cn_raw
                or series_cn_raw.lower() in {"original", "オリジナル", "unknown"}
                or series_cn_raw.casefold() == mat_clean.casefold()
                or _is_broken_fragment(series_cn_raw)
            )
            else series_cn_raw
        )

        if mat_clean:
            _add_clue(mat_clean, "title", base_w * 0.72, hit.engine, "原作", counts_for_consensus=not is_vlm_synth)
        if series_cn_clean:
            _add_clue(series_cn_clean, "title", base_w * 0.74, hit.engine, "中文原作", counts_for_consensus=not is_vlm_synth)

        char_names: list[str] = []
        for part in re.split(r"[,，、/／]+", hit.characters or ""):
            ch = normalize_unicode(part).strip(" -–—~·•()[]【】")
            if (
                ch
                and len(ch) >= 2
                and ch.lower() not in {"unknown", "original", "oc", "original character"}
                and not _is_broken_fragment(ch)
                and all(existing.casefold() != ch.casefold() for existing in char_names)
            ):
                char_names.append(ch)

        for ch in char_names[:2]:
            if mat_clean:
                _add_clue(f"{mat_clean} {ch}", "title", base_w * 0.90, hit.engine, "原作+角色", counts_for_consensus=not is_vlm_synth)
            if series_cn_clean:
                _add_clue(f"{series_cn_clean} {ch}", "title", base_w * 0.92, hit.engine, "中文原作+角色", counts_for_consensus=not is_vlm_synth)
            if not clean_titles or hit.engine in ("wd14", "animetrace", "saucenao", "vlm"):
                _add_clue(ch, "title", base_w * 0.78, hit.engine, "角色名", counts_for_consensus=not is_vlm_synth)

    # Apply cross-engine consensus boost & backfill source_engines
    for clue in clue_map.values():
        nk = to_simplified(clue.query).casefold()
        engines = sorted(norm_engines.get(nk) or ([clue.source_engine] if clue.source_engine else []))
        clue.source_engines = engines
        if len(engines) >= 3:
            mult = 1.28 if clue.source_engine == "vlm" else 1.22
            clue.weight = round(clue.weight * mult, 3)
        elif len(engines) == 2:
            mult = 1.22 if clue.source_engine == "vlm" else 1.12
            clue.weight = round(clue.weight * mult, 3)

    sorted_clues = sorted(clue_map.values(), key=lambda c: (-c.weight, len(c.query)))

    high_signal = [c for c in sorted_clues if c.weight >= 0.78]
    pool = high_signal if high_signal else sorted_clues[:2]

    max_q = max(2, int(max_auto_queries))
    auto_queries: list[ExtractedClue] = []
    seen_q: set[str] = set()
    seen_norm: set[str] = set()

    def _norm_q(q: str) -> str:
        return to_simplified(q).casefold()

    # Split visual hits vs OCR/VLM/character clues so neither drowns out the other
    text_pool = [c for c in pool if c.source_engine in ("ocr", "vlm", "wd14", "animetrace")]
    visual_pool = [c for c in pool if c.source_engine not in ("ocr", "vlm", "wd14", "animetrace")]

    # Authors/circles are the strongest recall anchors: a confirmed author surfaces
    # the whole catalogue, whereas a fourth spelling of the same series usually just
    # repeats the first result. Reserve their slots before titles.
    author_slot_cap = 2 if max_q >= 6 else 1
    title_cap = max(1, max_q - author_slot_cap)

    for clue in visual_pool:
        if len(auto_queries) >= author_slot_cap:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if clue.kind in ("author", "circle") and qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)

    # Near-duplicate titles (same work, differing only in spacing / script
    # variants / publisher wrapping) must not each consume a title slot; a single
    # work can otherwise occupy the whole budget with three spellings of itself.
    def _seat_key(text: str) -> str:
        stripped = re.sub(
            r"[\s\-–—~·•,，.。!！?？:：;；\"'()\[\]{}【】「」『』]+",
            "",
            to_simplified(text).casefold(),
        )
        return stripped

    seat_keys: set[str] = set()
    seat_series: list[str] = []

    def _shares_series(text: str, min_prefix: int = 8) -> bool:
        probe = _seat_key(text)
        if not probe:
            return False
        for kept in seat_series:
            common = 0
            for a, b in zip(probe, kept):
                if a != b:
                    break
                common += 1
            if common >= min_prefix:
                return True
        return False

    # A single engine can return a dozen unrelated albums at identical weight. Left
    # uncapped it takes every remaining title slot and the lower-weighted clue from
    # the engine that actually holds the answer is never searched.
    title_slots_by_engine: dict[str, int] = {}
    max_titles_per_engine = 2

    for clue in visual_pool:
        if len(auto_queries) >= author_slot_cap + title_cap:
            break
        if clue.kind not in ("title", "title_tw", "title_cn", "author_title"):
            continue
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if qk in seen_q or nk in seen_norm:
            continue
        sk = _seat_key(clue.query)
        if sk and sk in seat_keys:
            continue
        if _shares_series(clue.query):
            continue
        eng = clue.source_engine or ""
        if title_slots_by_engine.get(eng, 0) >= max_titles_per_engine:
            continue
        auto_queries.append(clue)
        seen_q.add(qk)
        seen_norm.add(nk)
        if sk:
            seat_keys.add(sk)
            seat_series.append(sk)
        title_slots_by_engine[eng] = title_slots_by_engine.get(eng, 0) + 1

    max_vis_weight = max((c.weight for c in visual_pool), default=0.0)
    text_slot_cap = 3 if (not visual_pool or max_vis_weight < 1.25 or len(auto_queries) <= 2 or max_q >= 9) else 2

    text_added = 0
    for clue in text_pool:
        if len(auto_queries) >= max_q or text_added >= text_slot_cap:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)
            text_added += 1

    for clue in pool:
        if len(auto_queries) >= max_q:
            break
        qk = clue.query.casefold()
        nk = _norm_q(clue.query)
        if qk not in seen_q and nk not in seen_norm:
            auto_queries.append(clue)
            seen_q.add(qk)
            seen_norm.add(nk)

    for clue in pool:
        if len(auto_queries) >= min(4, max_q):
            break
        qk = clue.query.casefold()
        if qk not in seen_q and clue.weight >= 1.15:
            auto_queries.append(clue)
            seen_q.add(qk)

    visible_clues = list(sorted_clues[:max(24, max_q + 10)])
    visible_keys = {c.query.casefold() for c in visible_clues}
    for aq in auto_queries:
        if aq.query.casefold() not in visible_keys:
            visible_clues.append(aq)
            visible_keys.add(aq.query.casefold())

    return auto_queries, visible_clues


def extract_clues_from_engine_results(
    results: list[EngineResult],
    max_auto_queries: int = 6,
) -> tuple[list[ExtractedClue], list[ExtractedClue]]:
    """Collect hits across all engine results and extract clues."""
    all_hits: list[UpstreamHit] = []
    for res in results:
        if res.status == "ok":
            all_hits.extend(res.hits)
    return extract_clues_from_hits(all_hits, max_auto_queries=max_auto_queries)
