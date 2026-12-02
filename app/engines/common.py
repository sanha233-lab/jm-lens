"""Shared helpers for upstream reverse image search engine adapters."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

_EH_COOKIE_NAMES = ("ipb_member_id", "ipb_pass_hash", "igneous")
_EH_KV_RE = re.compile(
    r"(?<![A-Za-z0-9_])(ipb_member_id|ipb_pass_hash|igneous)\s*=\s*([^;\s'\"\\^,\r\n]+)"
)


def format_ehentai_cookie_header(cookies: list[dict[str, Any]]) -> tuple[str, bool]:
    """Extract (cookie_header, has_exhentai) from browser/parsed cookie dicts."""
    chosen: dict[str, tuple[int, str]] = {}
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if name not in _EH_COOKIE_NAMES:
            continue
        val = str(c.get("value") or "").strip()
        if not val or any(ch.isspace() for ch in val) or ";" in val:
            continue
        domain = str(c.get("domain") or "").lower()
        is_ex = "exhentai.org" in domain
        low_v = val.lower()
        prio = 2 if (is_ex and low_v != "mystery") else (1 if low_v != "mystery" else 0)
        if name not in chosen or prio > chosen[name][0]:
            chosen[name] = (prio, val)

    member_id = chosen.get("ipb_member_id", (0, ""))[1]
    pass_hash = chosen.get("ipb_pass_hash", (0, ""))[1]
    if not member_id or not pass_hash:
        return "", False

    igneous = chosen.get("igneous", (0, ""))[1]
    parts = [f"ipb_member_id={member_id}", f"ipb_pass_hash={pass_hash}"]
    if igneous:
        parts.append(f"igneous={igneous}")
    has_ex = bool(igneous and igneous.lower() != "mystery")
    return "; ".join(parts), has_ex


def extract_ehentai_cookies(raw: str | None) -> tuple[str, bool]:
    """Extract clean E-Hentai/ExHentai cookies from header, cURL, TSV, or JSON text."""
    if not raw or not str(raw).strip():
        return "", False
    text = str(raw).strip()
    entries: list[dict[str, Any]] = []

    if text[0] in "[{":
        try:
            loaded = json.loads(text)
            if isinstance(loaded, dict) and isinstance(loaded.get("cookies"), list):
                loaded = loaded["cookies"]
            if isinstance(loaded, list):
                for item in loaded:
                    if isinstance(item, dict):
                        entries.append(item)
        except Exception:
            pass

    if not entries and "\t" in text:
        for line in text.splitlines():
            if "\t" not in line:
                continue
            cols = [col.strip() for col in line.split("\t")]
            if len(cols) >= 2 and cols[0] in _EH_COOKIE_NAMES:
                entries.append(
                    {
                        "name": cols[0],
                        "value": cols[1],
                        "domain": cols[2] if len(cols) >= 3 else "",
                    }
                )

    if not entries:
        cleaned = re.sub(r"[\^\\]\r?\n", " ", text)
        if re.match(r"^\s*curl\b", cleaned, re.I) and (
            '^"' in cleaned or "^&" in cleaned or "^=" in cleaned or "^^" in cleaned
        ):
            cleaned = re.sub(r"\^([\"&%^;=<>|])", r"\1", cleaned)
        for m in _EH_KV_RE.finditer(cleaned):
            val = m.group(2).strip().strip('"').strip("'").strip()
            if val:
                entries.append({"name": m.group(1), "value": val, "domain": ""})

    return format_ehentai_cookie_header(entries)


def sanitize_cookies(raw: str | None) -> str | None:
    """Sanitize a Cookie header string so PicImageSearch/curl_cffi parses it safely."""
    if not raw or not raw.strip():
        return None
    extracted, _ = extract_ehentai_cookies(raw)
    if extracted:
        return extracted
    parts: list[str] = []
    for chunk in raw.split(";"):
        piece = chunk.strip()
        if not piece or "=" not in piece:
            continue
        key, val = piece.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key:
            parts.append(f"{key}={val}")
    return "; ".join(parts) if parts else None


def parse_bracket_author_circle(title: str) -> tuple[str, str]:
    """Extract (circle, author) from leading doujinshi brackets like '[Circle (Author)] Title'."""
    if not title:
        return "", ""
    text = title.strip()
    match = re.match(r"^(?:\([^)]*\)\s*)?\[([^\[\]]+)\]", text)
    if not match:
        return "", ""
    inside = match.group(1).strip()
    # Skip non-author tags
    lowered = inside.lower()
    if any(k in lowered for k in ("chinese", "english", "pixiv", "twitter", "汉化", "漢化", "翻訳", "dl版", "ai")):
        return "", ""
    paren = re.match(r"^(.+?)\s*\(([^()]+)\)\s*$", inside)
    if paren:
        return paren.group(1).strip(), paren.group(2).strip()
    return "", inside


def classify_engine_error(engine: str, exc: Exception) -> tuple[str, str]:
    """Return user-friendly Chinese (error_message, hint) for common failures."""
    msg = str(exc) or exc.__class__.__name__
    low = msg.lower()

    if isinstance(exc, TimeoutError) or "timeout" in low or "timed out" in low:
        return f"{engine} 请求超时", "请检查网络或代理节点延迟，可在设置中调大请求超时时间"
    if isinstance(exc, httpx.ProxyError) or "proxy" in low or "socks" in low:
        return f"代理连接失败 ({msg[:80]})", "请确认本地代理端口是否已开启，或切换到直连模式"
    if isinstance(exc, httpx.ConnectError) or "connect" in low or "ssl" in low or "tls" in low:
        return f"网络连接失败 ({msg[:80]})", "国内直连可能无法访问该站点，建议在设置中开启代理"
    if "429" in low or "rate" in low or "limit" in low or "too many" in low:
        hint = "建议在设置中填写免费的 SauceNAO API Key" if engine == "SauceNAO" else "请求过于频繁，请稍等片刻后重试"
        return f"{engine} 触发频率限制 (429)", hint
    if "403" in low or "cloudflare" in low or "challenge" in low or "turnstile" in low:
        return f"{engine} 被 Cloudflare 或风控拦截 (403)", "可尝试更换代理出口 IP，或重点参考其他引擎结果"
    return f"{engine} 搜索异常: {msg[:120]}", "请检查代理设置或稍后重试"


def ensure_list_str(val: Any) -> list[str]:
    """Coerce an arbitrary value into a clean list of non-empty strings."""
    if not val:
        return []
    if isinstance(val, str):
        return [val.strip()] if val.strip() else []
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return [str(val).strip()] if str(val).strip() else []
