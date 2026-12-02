"""Headless system browser launcher (Edge/Chrome) via Playwright without bundling Chromium."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import weakref
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.config import AppConfig

_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()
_INVISIBLE_PATH_RE = re.compile(r"[\ufeff\u200b-\u200f\u202a-\u202e\u2066-\u2069]")

DEFAULT_BROWSER_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def clean_browser_executable_path(raw: str | None) -> str:
    """Strip Windows Properties BiDi/BOM marks and outer quotes from a browser path."""
    return _INVISIBLE_PATH_RE.sub("", str(raw or "")).strip().strip('"').strip("'").strip()


def find_system_browser(preferred: str = "") -> str | None:
    """Locate an installed Chrome or Edge executable on the host."""
    candidates: list[str] = []
    cleaned_pref = clean_browser_executable_path(preferred)
    if cleaned_pref:
        pref_path = Path(cleaned_pref)
        if pref_path.is_dir():
            candidates.append(str(pref_path / "chrome.exe"))
            candidates.append(str(pref_path / "msedge.exe"))
        else:
            candidates.append(cleaned_pref)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidates.append(str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        candidates.append(str(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    candidates.extend(DEFAULT_BROWSER_CANDIDATES)
    for exe_name in ("chrome", "google-chrome", "msedge"):
        found = shutil.which(exe_name)
        if found:
            candidates.append(found)

    for cand in candidates:
        try:
            if cand and Path(cand).is_file():
                return str(Path(cand))
        except OSError:
            continue
    return None


def _get_loop_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(2)
        _SEMAPHORES[loop] = sem
    return sem


def _build_playwright_proxy(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url or not proxy_url.strip():
        return None
    parsed = urlparse(proxy_url.strip())
    if not parsed.scheme or not parsed.hostname:
        return {"server": proxy_url.strip()}
    server = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        server += f":{parsed.port}"
    out: dict[str, str] = {"server": server}
    if parsed.username:
        out["username"] = parsed.username
    if parsed.password:
        out["password"] = parsed.password
    return out


async def run_with_browser(
    cfg: AppConfig,
    coro_fn: Callable[[Any], Awaitable[Any]],
) -> Any:
    """Launch headless local Edge/Chrome via Playwright and clean up safely."""
    browser_exe = find_system_browser(cfg.browser_executable)
    if not browser_exe:
        raise FileNotFoundError("未检测到本机 Edge 或 Chrome 浏览器")

    from playwright.async_api import async_playwright

    sem = _get_loop_semaphore()
    async with sem:
        async with async_playwright() as p:
            launch_kwargs: dict[str, Any] = {
                "executable_path": browser_exe,
                "headless": True,
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-gpu",
                ],
            }
            pw_proxy = _build_playwright_proxy(cfg.resolve_proxy())
            if pw_proxy:
                launch_kwargs["proxy"] = pw_proxy

            browser = await p.chromium.launch(**launch_kwargs)
            try:
                context = await browser.new_context(
                    locale="en-US",
                    viewport={"width": 1280, "height": 840},
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/134.0.0.0 Safari/537.36"
                    ),
                )
                try:
                    page = await context.new_page()
                    return await coro_fn(page)
                finally:
                    await context.close()
            finally:
                await browser.close()
