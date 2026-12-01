"""Google Lens reverse image search adapter powered by local Edge/Chrome via Playwright."""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from urllib.parse import urlparse

from app.config import AppConfig
from app.engines.browser_helper import find_system_browser, run_with_browser
from app.engines.common import classify_engine_error
from app.engines.models import EngineResult, UpstreamHit


def _has_captcha_block(url: str, body_text: str) -> bool:
    low_u = (url or "").lower()
    low_b = (body_text or "").lower()
    return (
        "/sorry/" in low_u
        or "detected unusual traffic" in low_b
        or "our systems have detected unusual traffic" in low_b
        or "i'm not a robot" in low_b
        or "g-recaptcha" in low_b
    )


def _strip_google_lens_site_affixes(title: str, site: str) -> str:
    """Remove leading/trailing publisher site labels captured inside Google Lens card text."""
    out = (title or "").strip()
    clean_site = (site or "").strip()
    if clean_site and len(out) > len(clean_site) + 3:
        if out.casefold().startswith(clean_site.casefold()):
            out = out[len(clean_site) :].strip(" ·|-:：")
        for sep in (" | ", "｜", " - ", " – ", " · "):
            suffix = f"{sep.strip()} {clean_site}".casefold()
            if out.casefold().endswith(suffix) and len(out) > len(suffix) + 3:
                out = out[: len(out) - len(suffix)].strip(" ·|-:：")
            alt_suffix = f"{sep}{clean_site}".casefold()
            if out.casefold().endswith(alt_suffix) and len(out) > len(alt_suffix) + 3:
                out = out[: len(out) - len(alt_suffix)].strip(" ·|-:：")
    return out


async def _query_google_lens_page(page, tmp_path: str, timeout_ms: int) -> tuple[str, list[dict[str, str]]]:
    await page.goto("https://www.google.com/imghp?hl=en&safe=off", wait_until="domcontentloaded", timeout=timeout_ms)
    content = await page.content()
    if _has_captcha_block(page.url, content):
        raise RuntimeError("GOOGLE_CAPTCHA_BLOCKED")

    cam_btn = page.locator('[aria-label="Search by image"], [data-base-lens-url]').first
    if await cam_btn.count():
        await cam_btn.click(timeout=5000)
        # The Lens input menu mounts asynchronously. A fixed 700ms wait intermittently
        # fired before the "upload a file" entry existed, which surfaced as a missing
        # upload entry and dropped the whole engine for that run.
        try:
            await page.wait_for_selector(
                'span:has-text("upload a file"), [role="button"]:has-text("upload a file"), input[type="file"]',
                timeout=6000,
            )
        except Exception:
            pass

    upload_trigger = page.locator('span:has-text("upload a file"), [role="button"]:has-text("upload a file")').first
    if await upload_trigger.count():
        async with page.expect_file_chooser(timeout=6000) as fc_info:
            await upload_trigger.click()
        fc = await fc_info.value
        await fc.set_files(tmp_path)
    else:
        file_input = page.locator('input[type="file"]').first
        if not await file_input.count():
            raise RuntimeError("未找到 Google Lens 图片上传入口")
        await file_input.set_input_files(tmp_path)

    await page.wait_for_url(re.compile(r"search\?vsrid=|lens\.google\.com|/sorry/"), timeout=min(18000, timeout_ms))
    if _has_captcha_block(page.url, await page.content()):
        raise RuntimeError("GOOGLE_CAPTCHA_BLOCKED")

    try:
        await page.wait_for_selector("a.LBcIee, #rso a[href]", timeout=6500)
    except Exception:
        pass
    await page.wait_for_timeout(2000)

    if _has_captcha_block(page.url, await page.content()):
        raise RuntimeError("GOOGLE_CAPTCHA_BLOCKED")

    raw_items: list[dict[str, str]] = await page.evaluate(
        """() => {
            const results = [];
            const seen = new Set();
            const collect = (els) => {
                for (const a of els) {
                    const href = a.getAttribute('href') || '';
                    if (!href) continue;
                    const absUrl = href.startsWith('http') ? href : ('https://www.google.com' + href);
                    if (/accounts\\.google|policies\\.google|support\\.google/.test(absUrl)) continue;
                    const txt = (a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
                    if (!txt || txt.length < 4) continue;
                    if (seen.has(txt + '|' + absUrl)) continue;
                    seen.add(txt + '|' + absUrl);
                    let site = '';
                    let thumb = '';
                    const card = a.closest('[data-ved], div') || a;
                    const img = card.querySelector('img[src^="http"], img[src^="data:image"]');
                    if (img) {
                        const s = img.getAttribute('src') || '';
                        if (s.startsWith('http')) thumb = s;
                    }
                    const spans = [...a.querySelectorAll('span, div')].map(el => (el.innerText || '').trim()).filter(Boolean);
                    if (spans.length >= 2) {
                        const firstLine = (spans[0].split('\\n')[0] || '').trim();
                        site = firstLine.slice(0, 40);
                    }
                    results.push({ href: absUrl, text: txt, site, thumb });
                    if (results.length >= 20) break;
                }
            };
            collect(document.querySelectorAll('a.LBcIee'));
            if (results.length < 5) {
                collect(document.querySelectorAll('#rso a[href^="http"], #search a[href^="/goto?"]'));
            }
            return results;
        }"""
    )
    return page.url, raw_items


async def search_google_lens(
    image_bytes: bytes,
    cfg: AppConfig,
    *,
    allow_retry: bool = True,
) -> EngineResult:
    """Query Google Lens using the host's installed Edge/Chrome browser."""
    start = time.perf_counter()
    if not find_system_browser(cfg.browser_executable):
        return EngineResult(
            engine="google_lens",
            status="error",
            elapsed_ms=int((time.perf_counter() - start) * 1000),
            error_message="未检测到本机 Edge 或 Chrome 浏览器",
            hint="可在设置中手动指定 msedge.exe 或 chrome.exe 路径",
        )

    fd, tmp_path = tempfile.mkstemp(prefix="jmlens_gl_", suffix=".jpg")
    os.close(fd)
    try:
        with open(tmp_path, "wb") as f:
            f.write(image_bytes)

        base_timeout_ms = max(16000, min(28000, int(cfg.request_timeout) * 1000))
        final_url = ""
        raw_items: list[dict[str, str]] = []
        last_exc: Exception | None = None
        max_attempts = 2 if allow_retry else 1
        for attempt in range(max_attempts):
            elapsed_so_far = time.perf_counter() - start
            attempt_timeout_ms = (
                base_timeout_ms
                if attempt == 0
                else max(8000, min(14000, int((25.0 - elapsed_so_far) * 1000)))
            )
            try:
                final_url, raw_items = await run_with_browser(
                    cfg,
                    lambda page, t_ms=attempt_timeout_ms: _query_google_lens_page(page, tmp_path, t_ms),
                )
                last_exc = None
                if raw_items:
                    break
            except Exception as exc:
                if "GOOGLE_CAPTCHA_BLOCKED" in str(exc):
                    raise
                last_exc = exc

            elapsed_so_far = time.perf_counter() - start
            if allow_retry and attempt == 0 and elapsed_so_far < 14.0:
                await asyncio.sleep(0.6)
            else:
                break

        if last_exc is not None and not raw_items:
            raise last_exc

        hits: list[UpstreamHit] = []
        seen_titles: set[str] = set()
        for item in raw_items[:15]:
            title = (item.get("text") or "").strip()
            raw_site = (item.get("site") or "").strip()
            site = raw_site.splitlines()[0].strip() if raw_site else ""
            url = (item.get("href") or "").strip()
            title = _strip_google_lens_site_affixes(title, site)
            if not title or title.casefold() in seen_titles:
                continue
            seen_titles.add(title.casefold())
            if not site and url:
                site = (urlparse(url).hostname or "").replace("www.", "")
            hits.append(
                UpstreamHit(
                    engine="google_lens",
                    title=title,
                    similarity=88.0 if len(hits) < 3 else 78.0,
                    url=url,
                    thumbnail=(item.get("thumb") or "").strip(),
                    source_site=site or "Google Lens",
                )
            )

        elapsed = int((time.perf_counter() - start) * 1000)
        return EngineResult(
            engine="google_lens",
            status="ok" if hits else "empty",
            elapsed_ms=elapsed,
            hits=hits,
            search_url=final_url,
            hint="本机 Edge 无头识图结果" if hits else "Google Lens 未返回可解析的视觉匹配卡片",
        )
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        if "GOOGLE_CAPTCHA_BLOCKED" in str(exc):
            return EngineResult(
                engine="google_lens",
                status="error",
                elapsed_ms=elapsed,
                error_message="Google Lens 触发人机验证，已自动跳过",
                hint="Google 临时风控该出口 IP，可更换代理节点或参考其他引擎结果",
            )
        msg, hint = classify_engine_error("Google Lens", exc)
        return EngineResult(
            engine="google_lens",
            status="error",
            elapsed_ms=elapsed,
            error_message=msg,
            hint=hint,
        )
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
