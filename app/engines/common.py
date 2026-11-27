"""Shared helpers for upstream reverse image search engine adapters."""

from __future__ import annotations

import re
from typing import Any

import httpx


def sanitize_cookies(raw: str | None) -> str | None:
    """Sanitize a Cookie header string so PicImageSearch.Network parses it safely."""
    if not raw or not raw.strip():
        return None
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
