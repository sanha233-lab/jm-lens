"""Cross-site metadata bridge: resolve gallery URLs and Romaji titles to exact Japanese titles/authors."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse

from curl_cffi.requests import AsyncSession
from rapidfuzz import fuzz

from app.config import AppConfig
from app.engines.models import UpstreamHit
from app.jm.client import ensure_ascii_ca_bundle

EH_URL_RE = re.compile(r"(?:e-hentai|exhentai)\.org/g/(\d+)/([0-9a-f]{8,16})", re.I)
NH_URL_RE = re.compile(r"https?://(?:www\.)?nhentai\.(?:net|to|xxx)/g/(\d+)", re.I)
DLSITE_CODE_RE = re.compile(r"\b([RVB]J\d{6,8})\b", re.I)
CJK_OR_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")

LATIN_NOISE_RE = re.compile(
    r"\b(?:ch\.?\s*\d+|chapter\s*\d+|vol\.?\s*\d+|part\s*\d+|page\s*\d+|"
    r"mtl|raw|english|chinese|translated|decensored|uncensored|censored|"
    r"digital|dl|hentai\d*|doujinshi|doujin|manga|webtoon|comics?|read|online|free|"
    r"akuma|exhentai|e-hentai|nhentai|hitomi|imhentai|hentaienvy|openhentai|toonfreak|utoon|manwa|"
    r"hentaipaw|hentaiera|hentaifox|hentairead|hentai2read|tsumino|pururin|simplyhentai|ero-cluster|asmhentai|9hentai|3hentai|hentainexus)\b",
    re.I,
)


def parse_dlsite_product_item(item: dict[str, Any], code: str = "") -> UpstreamHit | None:
    """Convert a DLsite product.json entry into a normalized Japanese UpstreamHit."""
    if not isinstance(item, dict):
        return None
    work_name = str(item.get("work_name") or "").strip()
    if not work_name:
        return None
    workno = str(item.get("workno") or code or "").strip().upper()
    circle = str(item.get("maker_name") or "").strip()

    author = ""
    creaters = item.get("creaters")
    if isinstance(creaters, dict):
        illust = creaters.get("illust")
        if isinstance(illust, list):
            for entry in illust:
                name = str(entry.get("name") or "").strip() if isinstance(entry, dict) else str(entry or "").strip()
                if name:
                    author = name
                    break

    tags: list[str] = []
    if isinstance(item.get("genres"), list):
        for g in item["genres"]:
            if isinstance(g, dict):
                gname = str(g.get("name") or "").strip()
                if gname and gname not in tags:
                    tags.append(gname)

    url = f"https://www.dlsite.com/maniax/work/=/product_id/{workno}.html" if workno else ""
    return UpstreamHit(
        engine="ehentai",
        title=work_name,
        title_jp=work_name,
        author=author,
        circle=circle,
        similarity=91.0,
        url=url,
        ext_urls=[url] if url else [],
        source_site="跨站元数据还原 (DLsite)",
        tags=tags[:10],
        extra={"dlsite_code": workno},
    )


def parse_eh_gdata_item(meta: dict[str, Any]) -> UpstreamHit | None:
    """Convert an api.e-hentai.org gmetadata entry into a normalized UpstreamHit."""
    gid = meta.get("gid")
    token = meta.get("token") or ""
    title = str(meta.get("title") or "").strip()
    title_jp = str(meta.get("title_jpn") or "").strip()
    if not (title or title_jp):
        return None

    author = ""
    circle = ""
    clean_tags: list[str] = []
    for raw_tag in meta.get("tags") or []:
        t = str(raw_tag)
        if t.startswith("artist:") and not author:
            author = t.split(":", 1)[1].strip()
        elif t.startswith("group:") and not circle:
            circle = t.split(":", 1)[1].strip()
        clean_tags.append(t)

    eh_url = f"https://e-hentai.org/g/{gid}/{token}/" if gid and token else ""
    return UpstreamHit(
        engine="ehentai",
        title=title_jp or title,
        title_jp=title_jp,
        author=author,
        circle=circle,
        similarity=92.0 if title_jp else 86.0,
        url=eh_url,
        thumbnail=str(meta.get("thumb") or "").strip(),
        source_site="跨站元数据还原 (E-Hentai GData)",
        tags=clean_tags[:12],
    )


def _clean_latin_search_query(raw_title: str) -> str:
    txt = LATIN_NOISE_RE.sub(" ", raw_title or "")
    for seg in re.split(r"[|+＋｜]+", txt):
        sub = re.sub(r"[\[\]\(\)<>/\\–—\-:]+", " ", seg)
        sub = re.sub(r"\s+", " ", sub).strip()
        if not sub or CJK_OR_KANA_RE.search(sub):
            continue
        words = [w for w in sub.split(" ") if len(w) >= 2 and not w.isdigit()]
        if 2 <= len(words) <= 7:
            joined = " ".join(words)
            if 7 <= len(joined) <= 60:
                return joined
    return ""


async def resolve_cross_site_metadata(hits: list[UpstreamHit], cfg: AppConfig) -> list[UpstreamHit]:
    """
    Resolve gallery URLs and Romaji/English hit titles back to authoritative Japanese titles/authors.
    Bounded cleanly to ~10s so overall latency remains responsive.
    """
    if not hits:
        return []

    proxy = cfg.resolve_proxy()
    ca_bundle = ensure_ascii_ca_bundle()
    resolved: list[UpstreamHit] = []
    seen_keys: set[str] = set()

    def _push_hit(item: UpstreamHit) -> None:
        key = (item.title_jp or item.title or "").casefold()
        if not key or key in seen_keys:
            return
        seen_keys.add(key)
        resolved.append(item)

    async def _run() -> None:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            verify=ca_bundle,
            timeout=10,
        ) as session:
            # 1. Direct E-Hentai / ExHentai gallery URLs found in Yandex/SauceNAO/Google Lens
            direct_pairs: list[list[Any]] = []
            seen_gids: set[str] = set()
            for h in hits:
                for u in [h.url, *h.ext_urls]:
                    m = EH_URL_RE.search(u or "")
                    if m:
                        gid_s, tok = m.group(1), m.group(2)
                        if gid_s not in seen_gids:
                            seen_gids.add(gid_s)
                            direct_pairs.append([int(gid_s), tok])
                        if len(direct_pairs) >= 12:
                            break
                if len(direct_pairs) >= 12:
                    break

            if direct_pairs:
                try:
                    api = await session.post(
                        "https://api.e-hentai.org/api.php",
                        json={"method": "gdata", "gidlist": direct_pairs, "namespace": 1},
                    )
                    if api.status_code == 200:
                        for meta in api.json().get("gmetadata") or []:
                            parsed_hit = parse_eh_gdata_item(meta)
                            if parsed_hit:
                                _push_hit(parsed_hit)
                except Exception:
                    pass

            # 2. Romaji / English -> Japanese Original Title via E-Hentai Search + GData
            romaji_queries: list[str] = []
            seen_rq: set[str] = set()
            for h in hits:
                if h.engine in ("ocr", "ehentai"):
                    continue
                if h.engine == "saucenao" and h.title_jp and CJK_OR_KANA_RE.search(h.title_jp):
                    continue
                eng_extra = str((h.extra or {}).get("eng_name") or "").strip()
                for raw_cand in (h.title, h.title_jp, eng_extra):
                    q = _clean_latin_search_query(raw_cand)
                    if q and q.casefold() not in seen_rq:
                        seen_rq.add(q.casefold())
                        romaji_queries.append(q)
                    if len(romaji_queries) >= 4:
                        break
                if len(romaji_queries) >= 4:
                    break

            sem = asyncio.Semaphore(2)

            async def _bridge_romaji(core_q: str) -> None:
                async with sem:
                    try:
                        words = core_q.split()
                        queries_to_try: list[str] = [core_q]
                        if len(words) >= 3:
                            prefix2 = " ".join(words[:2])
                            if prefix2 not in queries_to_try:
                                queries_to_try.append(prefix2)
                        if len(words) >= 4:
                            for sub in (" ".join(words[:3]), " ".join(words[-3:])):
                                if sub not in queries_to_try:
                                    queries_to_try.append(sub)

                        found_pairs: list[list[Any]] = []
                        local_gids = set(seen_gids)
                        for sub_q in queries_to_try:
                            resp = await session.get(
                                "https://e-hentai.org/",
                                params={"f_search": sub_q},
                            )
                            if resp.status_code != 200:
                                continue
                            for gid_s, tok in EH_URL_RE.findall(resp.text)[:8]:
                                if gid_s not in local_gids:
                                    local_gids.add(gid_s)
                                    found_pairs.append([int(gid_s), tok])
                            if found_pairs:
                                break

                        if not found_pairs:
                            return
                        api = await session.post(
                            "https://api.e-hentai.org/api.php",
                            json={"method": "gdata", "gidlist": found_pairs[:8], "namespace": 1},
                        )
                        if api.status_code != 200:
                            return
                        for meta in api.json().get("gmetadata") or []:
                            en_t = str(meta.get("title") or "")
                            jp_t = str(meta.get("title_jpn") or "")
                            if not jp_t or not CJK_OR_KANA_RE.search(jp_t):
                                continue
                            if fuzz.token_set_ratio(core_q.lower(), en_t.lower()) >= 65:
                                parsed_hit = parse_eh_gdata_item(meta)
                                if parsed_hit:
                                    _push_hit(parsed_hit)
                    except Exception:
                        pass

            if romaji_queries:
                await asyncio.gather(*[_bridge_romaji(q) for q in romaji_queries])

            # 3. Fallback direct nHentai gallery HTML subtitle lookup for up to 2 direct URLs
            nh_urls: list[str] = []
            for h in hits:
                for u in [h.url, *h.ext_urls]:
                    if NH_URL_RE.match(u or "") and u not in nh_urls:
                        nh_urls.append(u)
                    if len(nh_urls) >= 2:
                        break
                if len(nh_urls) >= 2:
                    break

            for nu in nh_urls:
                try:
                    rn = await session.get(nu)
                    if rn.status_code == 200:
                        m_jp = re.search(r'<h2 class="title"[^>]*>(.*?)</h2>', rn.text, re.S)
                        if m_jp:
                            raw_inner = re.sub(r"<[^>]+>", " ", m_jp.group(1))
                            clean_jp = re.sub(r"\s+", " ", raw_inner).strip()
                            if clean_jp and CJK_OR_KANA_RE.search(clean_jp):
                                host = (urlparse(nu).hostname or "").replace("www.", "")
                                _push_hit(
                                    UpstreamHit(
                                        engine="ehentai",
                                        title=clean_jp,
                                        title_jp=clean_jp,
                                        similarity=89.0,
                                        url=nu,
                                        source_site=f"跨站日文原名还原 ({host})",
                                    )
                                )
                except Exception:
                    pass

            # 4. Direct DLsite RJ/VJ/BJ code lookup (up to 2 codes)
            dlsite_codes: list[str] = []
            for h in hits:
                for src in [h.url, *h.ext_urls, h.title, h.title_jp]:
                    for code in DLSITE_CODE_RE.findall(src or ""):
                        up_code = code.upper()
                        if up_code not in dlsite_codes:
                            dlsite_codes.append(up_code)
                        if len(dlsite_codes) >= 2:
                            break
                    if len(dlsite_codes) >= 2:
                        break
                if len(dlsite_codes) >= 2:
                    break

            for dl_code in dlsite_codes:
                try:
                    rd = await session.get(
                        "https://www.dlsite.com/maniax/api/=/product.json",
                        params={"workno": dl_code},
                    )
                    if rd.status_code == 200:
                        items = rd.json()
                        if isinstance(items, list) and items:
                            dl_hit = parse_dlsite_product_item(items[0], dl_code)
                            if dl_hit:
                                _push_hit(dl_hit)
                except Exception:
                    pass

    try:
        await asyncio.wait_for(_run(), timeout=11.0)
    except Exception:
        pass
    return resolved
