"""E-Hentai / ExHentai reverse image search adapter using curl_cffi Chrome TLS impersonation."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from curl_cffi import CurlMime
from curl_cffi.requests import AsyncSession
from PicImageSearch.model.ehentai import EHentaiResponse

from app.config import AppConfig
from app.engines.browser_helper import (
    _build_playwright_proxy,
    clean_browser_executable_path,
    find_system_browser,
)
from app.engines.common import (
    classify_engine_error,
    parse_bracket_author_circle,
    sanitize_cookies,
)
from app.engines.models import EngineResult, UpstreamHit
from app.jm.client import ensure_ascii_ca_bundle

_EH_AUTH_URLS = (
    "https://forums.e-hentai.org",
    "https://e-hentai.org",
    "https://exhentai.org",
)
_EH_LOGIN_URL = "https://forums.e-hentai.org/index.php?act=Login&CODE=00"


def _cookies_to_dict(cookie_str: str | None) -> dict[str, str]:
    if not cookie_str:
        return {}
    out: dict[str, str] = {}
    for part in cookie_str.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


async def search_ehentai(image_bytes: bytes, cfg: AppConfig) -> EngineResult:
    """Search E-Hentai or ExHentai with Chrome TLS fingerprint to bypass Varnish 403."""
    start = time.perf_counter()
    proxy = cfg.resolve_proxy()
    cookie_str = sanitize_cookies(cfg.ehentai_cookies)
    cookie_dict = _cookies_to_dict(cookie_str)
    use_ex = bool(cfg.use_exhentai and cookie_dict)

    lookup_url = (
        "https://upld.exhentai.org/upld/image_lookup.php"
        if use_ex
        else "https://upld.e-hentai.org/image_lookup.php"
    )
    referer = "https://exhentai.org/" if use_ex else "https://e-hentai.org/"

    mp = CurlMime()
    mp.addpart(name="f_sfile", data=b"File Search")
    mp.addpart(name="sfile", content_type="image/jpeg", filename="image.jpg", data=image_bytes)
    mp.addpart(name="fs_similar", data=b"on")
    if use_ex:
        mp.addpart(name="fs_exp", data=b"on")

    try:
        async with AsyncSession(
            impersonate="chrome",
            proxy=proxy,
            cookies=cookie_dict or None,
            timeout=cfg.request_timeout,
            verify=ensure_ascii_ca_bundle(),
        ) as session:
            resp = await session.post(
                lookup_url,
                multipart=mp,
                headers={"Referer": referer},
                allow_redirects=True,
            )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        err_msg, hint = classify_engine_error("E-Hentai", exc)
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message=err_msg,
            hint=hint,
        )
    finally:
        try:
            mp.close()
        except Exception:
            pass

    elapsed = int((time.perf_counter() - start) * 1000)
    html = resp.text or ""
    low_html = html.lower()
    final_url = str(resp.url or "")

    if resp.status_code == 403 or "administrative rules" in low_html:
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message="E-Hentai 拒绝当前 IP 请求 (HTTP 403)",
            hint="请切换代理出口节点或配置 E站 Cookie",
            search_url=final_url,
        )

    if "temporarily banned" in low_html or "excessive page loads" in low_html:
        return EngineResult(
            engine="ehentai",
            status="error",
            elapsed_ms=elapsed,
            error_message="当前 IP 暂时被 E-Hentai 限流封禁",
            hint="请切换代理节点后重试",
            search_url=final_url,
        )

    parsed = EHentaiResponse(html, final_url)

    if use_ex and not parsed.raw and ("exhentai.org" in final_url or len(html) < 500):
        if "itg" not in low_html and "no unfiltered results" not in low_html:
            return EngineResult(
                engine="ehentai",
                status="error",
                elapsed_ms=elapsed,
                error_message="ExHentai (里站) 认证失败或返回空页面",
                hint="请检查设置中的 E站 Cookie 是否有效，或暂时关闭里站开关",
                search_url=final_url,
            )

    hits: list[UpstreamHit] = []
    for item in parsed.raw[:12]:
        title = str(item.title or "").strip()
        circle, author = parse_bracket_author_circle(title)
        gallery_type = str(getattr(item, "type", "") or "").strip()
        url = str(getattr(item, "url", "") or "").strip()
        tags = [str(t) for t in (getattr(item, "tags", None) or []) if str(t).strip()]

        if not author:
            for tag in tags:
                if tag.startswith("artist:"):
                    author = tag.split(":", 1)[1].strip()
                    break
        if not circle:
            for tag in tags:
                if tag.startswith("group:"):
                    circle = tag.split(":", 1)[1].strip()
                    break

        hits.append(
            UpstreamHit(
                engine="ehentai",
                title=title,
                title_jp="",
                author=author,
                circle=circle,
                similarity=None,
                url=url,
                ext_urls=[url] if url else [],
                thumbnail=str(getattr(item, "thumbnail", "") or ""),
                source_site=f"{'ExHentai' if use_ex else 'E-Hentai'} ({gallery_type})" if gallery_type else ("ExHentai" if use_ex else "E-Hentai"),
                tags=tags,
                extra={"date": str(getattr(item, "date", "") or "")},
            )
        )

    return EngineResult(
        engine="ehentai",
        status="ok" if hits else "empty",
        elapsed_ms=elapsed,
        hits=hits,
        search_url=final_url,
    )


def format_ehentai_cookie_header(cookies: list[dict[str, Any]]) -> tuple[str, bool]:
    """Extract (cookie_header, has_exhentai) from browser cookie dicts."""
    chosen: dict[str, tuple[int, str]] = {}
    for c in cookies:
        name = str(c.get("name") or "").strip()
        if name not in ("ipb_member_id", "ipb_pass_hash", "igneous"):
            continue
        val = str(c.get("value") or "").strip()
        if not val:
            continue
        domain = str(c.get("domain") or "").lower()
        is_ex = "exhentai.org" in domain
        prio = 2 if (is_ex and val.lower() != "mystery") else (1 if is_ex else 0)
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


async def capture_exhentai_cookies_via_browser(
    cfg: AppConfig,
    timeout_sec: int = 180,
) -> dict[str, Any]:
    """Open a visible Chrome/Edge window for E-Hentai login and capture ExHentai cookies."""
    explicit_raw = clean_browser_executable_path(cfg.browser_executable)
    if explicit_raw:
        p = Path(explicit_raw)
        if p.is_dir():
            if (p / "chrome.exe").is_file():
                p = p / "chrome.exe"
            elif (p / "msedge.exe").is_file():
                p = p / "msedge.exe"
        if not p.is_file():
            return {
                "ok": False,
                "has_exhentai": False,
                "cookies": "",
                "cookie_names": [],
                "message": f"指定的浏览器路径不存在，请检查路径: {explicit_raw}",
            }
        browser_exe: str | None = str(p)
    else:
        browser_exe = find_system_browser("")
    if not browser_exe:
        return {
            "ok": False,
            "has_exhentai": False,
            "cookies": "",
            "cookie_names": [],
            "message": "未检测到本机 Chrome 或 Edge 浏览器",
        }

    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "executable_path": browser_exe,
            "headless": False,
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
            ],
        }
        pw_proxy = _build_playwright_proxy(cfg.resolve_proxy())
        if pw_proxy:
            launch_kwargs["proxy"] = pw_proxy

        browser = await p.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context(
                viewport={"width": 1180, "height": 820},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/134.0.0.0 Safari/537.36"
                ),
            )
            try:
                page = await context.new_page()
                disconnected = False

                def _on_disconnect(*_: Any) -> None:
                    nonlocal disconnected
                    disconnected = True

                browser.on("disconnected", _on_disconnect)
                await page.goto(_EH_LOGIN_URL, wait_until="domcontentloaded", timeout=30000)

                logged_in = False
                deadline = time.monotonic() + max(15, int(timeout_sec))
                while time.monotonic() < deadline and not disconnected:
                    if page.is_closed():
                        break
                    try:
                        cur_cookies = await context.cookies(list(_EH_AUTH_URLS))
                    except Exception:
                        break
                    base_header, _ = format_ehentai_cookie_header(cur_cookies)
                    if base_header:
                        logged_in = True
                        break
                    await asyncio.sleep(1.0)

                if not logged_in:
                    return {
                        "ok": False,
                        "has_exhentai": False,
                        "cookies": "",
                        "cookie_names": [],
                        "message": "等待登录超时或浏览器已关闭，未获取到 Cookie",
                    }

                for target_url, wait_ms in (("https://e-hentai.org/", 20000), ("https://exhentai.org/", 25000)):
                    try:
                        await page.goto(target_url, wait_until="domcontentloaded", timeout=wait_ms)
                    except Exception:
                        pass

                all_cookies = await context.cookies(list(_EH_AUTH_URLS))
                cookie_str, has_ex = format_ehentai_cookie_header(all_cookies)
                if not has_ex:
                    await asyncio.sleep(1.5)
                    try:
                        await page.goto("https://exhentai.org/", wait_until="domcontentloaded", timeout=20000)
                        all_cookies = await context.cookies(list(_EH_AUTH_URLS))
                        cookie_str, has_ex = format_ehentai_cookie_header(all_cookies)
                    except Exception:
                        pass

                names = [k for k in ("ipb_member_id", "ipb_pass_hash", "igneous") if f"{k}=" in cookie_str]
                if not cookie_str:
                    return {
                        "ok": False,
                        "has_exhentai": False,
                        "cookies": "",
                        "cookie_names": [],
                        "message": "登录后未能读取到有效 Cookie，请重试",
                    }
                msg = (
                    "已成功获取 ExHentai (里站) Cookie 并自动启用里站识图"
                    if has_ex
                    else "已获取 E-Hentai 登录 Cookie，但未取得有效的 ExHentai igneous（可能该账号暂未获得里站权限或当前节点受限），已保存基础 Cookie"
                )
                return {
                    "ok": True,
                    "has_exhentai": has_ex,
                    "cookies": cookie_str,
                    "cookie_names": names,
                    "message": msg,
                }
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
        finally:
            try:
                await browser.close()
            except Exception:
                pass
