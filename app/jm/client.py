"""Thread-safe async wrapper around jmcomic client with non-ASCII CA path handling."""

from __future__ import annotations

import asyncio
import io
import math
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import certifi
from jmcomic import JmImageTool, JmOption
from PIL import Image

from app.config import AppConfig
from app.paths import get_thumbs_dir

_CA_LOCK = threading.Lock()
_ASCII_CA_PATH: str | None = None


def ensure_ascii_ca_bundle() -> str:
    """
    Ensure libcurl (used by curl_cffi inside jmcomic) receives an ASCII-only CA file path.
    On Windows, libcurl's C fopen fails with curl(77) if certifi.where() sits inside a
    folder containing non-ASCII characters (like curly quotes or Chinese directory names).
    """
    global _ASCII_CA_PATH
    with _CA_LOCK:
        if _ASCII_CA_PATH and Path(_ASCII_CA_PATH).is_file():
            return _ASCII_CA_PATH

        src = Path(certifi.where())
        if str(src).isascii() and src.is_file():
            _ASCII_CA_PATH = str(src)
            return _ASCII_CA_PATH

        candidates = [
            Path(tempfile.gettempdir()) / "jm_lens_cacert.pem",
            Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "JMLens" / "cacert.pem",
        ]
        chosen: Path | None = None
        for cand in candidates:
            if str(cand).isascii():
                try:
                    cand.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, cand)
                    chosen = cand
                    break
                except OSError:
                    continue

        final_path = str(chosen or src)
        os.environ["CURL_CA_BUNDLE"] = final_path
        os.environ["SSL_CERT_FILE"] = final_path
        certifi.where = lambda: final_path  # type: ignore[assignment]
        _ASCII_CA_PATH = final_path
        return final_path


def _extract_category_name(raw_cat: Any) -> str:
    if isinstance(raw_cat, dict):
        return str(raw_cat.get("title") or raw_cat.get("name") or "").strip()
    return str(raw_cat or "").strip()


def unscramble_jm_image(img_src: Image.Image, num: int) -> Image.Image:
    """Decode scrambled JMComic page strips strictly in memory."""
    src = img_src.convert("RGB")
    if num <= 0:
        return src
    w, h = src.size
    decoded = Image.new("RGB", (w, h))
    over = h % num
    for i in range(num):
        move = math.floor(h / num)
        y_src = h - (move * (i + 1)) - over
        y_dst = move * i
        if i == 0:
            move += over
        else:
            y_dst += over
        decoded.paste(
            src.crop((0, y_src, w, y_src + move)),
            (0, y_dst, w, y_dst + move),
        )
    return decoded


class JmClientWrapper:
    """Manages cached jmcomic API clients, searches, album metadata, and cover downloads."""

    def __init__(self, thumbs_dir: Path | None = None) -> None:
        self._thumbs_dir = thumbs_dir or get_thumbs_dir()
        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._client_lock = threading.RLock()
        self._local = threading.local()
        self._cover_locks: dict[str, asyncio.Lock] = {}
        self._cover_locks_guard = threading.Lock()
        self._cover_sem = asyncio.Semaphore(6)
        self._page_sem = asyncio.Semaphore(4)

    def _get_cover_lock(self, album_id: str) -> asyncio.Lock:
        with self._cover_locks_guard:
            lock = self._cover_locks.get(album_id)
            if lock is None:
                lock = asyncio.Lock()
                self._cover_locks[album_id] = lock
            return lock

    def _build_client_sync(self, cfg: AppConfig, force_refresh: bool = False) -> Any:
        ca_path = ensure_ascii_ca_bundle()
        proxy = cfg.resolve_jm_proxy()
        domains = tuple(cfg.jm_domains)
        key = (proxy, domains)

        cached_key = getattr(self._local, "key", None)
        cached_client = getattr(self._local, "client", None)
        if not force_refresh and cached_client is not None and cached_key == key:
            return cached_client

        proxies_dict = {"http": proxy, "https": proxy} if proxy else None
        option_dict: dict[str, Any] = {
            "log": False,
            "client": {
                "impl": "api",
                "domain": list(domains),
                "retry_times": 3,
                "postman": {
                    "type": "curl_cffi",
                    "meta_data": {
                        "impersonate": "chrome",
                        "headers": None,
                        "proxies": proxies_dict,
                        "verify": ca_path,
                    },
                },
            },
        }
        opt = JmOption.construct(option_dict)
        client = opt.new_jm_client()
        self._local.client = client
        self._local.key = key
        return client

    def _search_sync(self, query: str, cfg: AppConfig, page: int = 1) -> list[dict[str, Any]]:
        client = self._build_client_sync(cfg)
        search_page = client.search_site(search_query=query, page=page)
        results: list[dict[str, Any]] = []

        if getattr(search_page, "is_single_album", False):
            album = search_page.single_album
            results.append(
                {
                    "album_id": str(album.album_id),
                    "title": str(album.name or "").strip(),
                    "author": str(getattr(album, "author", "") or "").strip(),
                    "authors": list(getattr(album, "authors", []) or []),
                    "category": "",
                    "tags": list(getattr(album, "tags", []) or []),
                    "page_count": getattr(album, "page_count", None),
                }
            )
            return results

        for aid, info in getattr(search_page, "content", []) or []:
            info_dict = info if isinstance(info, dict) else {}
            results.append(
                {
                    "album_id": str(aid),
                    "title": str(info_dict.get("name") or "").strip(),
                    "author": str(info_dict.get("author") or "").strip(),
                    "authors": [str(info_dict.get("author"))] if info_dict.get("author") else [],
                    "category": _extract_category_name(info_dict.get("category") or info_dict.get("category_sub")),
                    "tags": [str(t) for t in (info_dict.get("tags") or []) if str(t).strip()],
                    "page_count": None,
                }
            )
        return results

    def _album_detail_sync(self, album_id: str, cfg: AppConfig) -> dict[str, Any] | None:
        client = self._build_client_sync(cfg)
        album = client.get_album_detail(str(album_id))
        if not album:
            return None
        authors = [str(a).strip() for a in (getattr(album, "authors", []) or []) if str(a).strip()]
        works = [str(w).strip() for w in (getattr(album, "works", []) or []) if str(w).strip()]
        actors = [str(a).strip() for a in (getattr(album, "actors", []) or []) if str(a).strip()]
        tags = [str(t).strip() for t in (getattr(album, "tags", []) or []) if str(t).strip()]
        return {
            "album_id": str(album.album_id),
            "title": str(album.name or "").strip(),
            "author": authors[0] if authors else str(getattr(album, "author", "") or "").strip(),
            "authors": authors,
            "category": works[0] if works else "",
            "tags": list(dict.fromkeys([*tags, *works, *actors])),
            "page_count": int(getattr(album, "page_count", 0) or 0) or None,
        }

    def _download_cover_sync(
        self,
        album_id: str,
        dest: Path,
        cfg: AppConfig,
        force_refresh: bool = False,
    ) -> Path:
        client = self._build_client_sync(cfg, force_refresh=force_refresh)
        tmp = dest.with_name(f"{dest.stem}.tmp.jpg")
        try:
            client.download_album_cover(str(album_id), str(tmp))
            if not tmp.is_file() or tmp.stat().st_size == 0:
                raise FileNotFoundError(f"下载封面失败: {album_id}")
            tmp.replace(dest)
            return dest
        except Exception:
            if tmp.is_file():
                try:
                    tmp.unlink()
                except OSError:
                    pass
            raise

    async def search(self, query: str, cfg: AppConfig, page: int = 1) -> list[dict[str, Any]]:
        """Search JMComic asynchronously in worker thread."""
        return await asyncio.to_thread(self._search_sync, query, cfg, page)

    async def get_album_detail(self, album_id: str, cfg: AppConfig) -> dict[str, Any] | None:
        """Fetch detailed album metadata asynchronously."""
        return await asyncio.to_thread(self._album_detail_sync, album_id, cfg)

    async def get_cover_path(self, album_id: str, cfg: AppConfig) -> Path:
        """Return cached cover file path, downloading from JM if absent with bounded concurrency."""
        safe_id = "".join(ch for ch in str(album_id) if ch.isdigit())
        if not safe_id:
            raise ValueError("无效的禁漫车牌号")
        dest = self._thumbs_dir / f"jm_{safe_id}.jpg"
        if dest.is_file() and dest.stat().st_size > 0:
            return dest

        lock = self._get_cover_lock(safe_id)
        async with lock:
            if dest.is_file() and dest.stat().st_size > 0:
                return dest
            async with self._cover_sem:
                try:
                    return await asyncio.to_thread(self._download_cover_sync, safe_id, dest, cfg, False)
                except Exception:
                    return await asyncio.to_thread(self._download_cover_sync, safe_id, dest, cfg, True)

    async def test_connection(self, cfg: AppConfig) -> dict[str, Any]:
        """Measure JMComic API reachability and active domain."""
        start = time.perf_counter()

        def _probe() -> list[str]:
            client = self._build_client_sync(cfg, force_refresh=True)
            return list(getattr(client, "domain_list", []) or [])

        try:
            domains = await asyncio.wait_for(asyncio.to_thread(_probe), timeout=max(10, cfg.request_timeout))
            latency = int((time.perf_counter() - start) * 1000)
            return {
                "ok": True,
                "latency_ms": latency,
                "domain": domains[0] if domains else "",
                "message": f"连接成功 ({domains[0]})" if domains else "连接成功",
            }
        except Exception as exc:
            latency = int((time.perf_counter() - start) * 1000)
            return {
                "ok": False,
                "latency_ms": latency,
                "domain": "",
                "message": str(exc)[:180],
            }

    def _get_album_chapters_sync(self, album_id: str, cfg: AppConfig) -> list[dict[str, Any]]:
        client = self._build_client_sync(cfg)
        album = client.get_album_detail(str(album_id))
        if not album:
            return []
        ep_list = list(getattr(album, "episode_list", []) or [])
        total_pc = int(getattr(album, "page_count", 0) or 0) or None
        if not ep_list:
            return [
                {
                    "photo_id": str(album.album_id),
                    "sort": "1",
                    "title": str(album.name or "").strip(),
                    "page_count": total_pc,
                }
            ]
        chapters: list[dict[str, Any]] = []
        seen_pids: set[str] = set()
        for idx, ep in enumerate(ep_list):
            if isinstance(ep, (list, tuple)) and len(ep) >= 1:
                pid = str(ep[0]).strip()
                sort_val = str(ep[1]).strip() if len(ep) > 1 else str(idx + 1)
                ep_title = str(ep[2]).strip() if len(ep) > 2 else ""
            else:
                pid = str(getattr(ep, "photo_id", "") or "").strip()
                sort_val = str(idx + 1)
                ep_title = str(getattr(ep, "name", "") or "").strip()
            if not pid or pid in seen_pids:
                continue
            seen_pids.add(pid)
            chapters.append(
                {
                    "photo_id": pid,
                    "sort": sort_val,
                    "title": ep_title,
                    "page_count": total_pc,
                }
            )
        return chapters

    def _get_photo_images_sync(self, photo_id: str, cfg: AppConfig) -> list[Any]:
        client = self._build_client_sync(cfg)
        photo = client.get_photo_detail(str(photo_id), fetch_album=False, fetch_scramble_id=True)
        if not photo:
            return []
        if not getattr(photo, "scramble_id", None):
            photo.scramble_id = "220980"
        return list(photo)

    def _fetch_page_image_sync(self, image_detail: Any, cfg: AppConfig) -> Image.Image | None:
        client = self._build_client_sync(cfg)
        resp = client.get_jm_image(image_detail.download_url)
        raw_bytes = getattr(resp, "content", b"") or b""
        if not raw_bytes:
            return None
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            num = JmImageTool.get_num_by_detail(image_detail)
            return unscramble_jm_image(opened, int(num))

    async def get_album_chapters(self, album_id: str, cfg: AppConfig) -> list[dict[str, Any]]:
        """Fetch ordered chapter descriptors for a JMComic album."""
        return await asyncio.to_thread(self._get_album_chapters_sync, album_id, cfg)

    async def get_photo_images(self, photo_id: str, cfg: AppConfig) -> list[Any]:
        """Fetch JmImageDetail descriptors for a single chapter/photo."""
        return await asyncio.to_thread(self._get_photo_images_sync, photo_id, cfg)

    async def fetch_page_image(self, image_detail: Any, cfg: AppConfig) -> Image.Image | None:
        """Download and unscramble one inner comic page strictly in memory."""
        async with self._page_sem:
            try:
                return await asyncio.to_thread(self._fetch_page_image_sync, image_detail, cfg)
            except Exception:
                return None
