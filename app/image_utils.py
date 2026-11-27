"""Image loading, cropping, border auto-trimming, and safe URL download helpers."""

from __future__ import annotations

import io
import ipaddress
import math
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image, ImageChops, ImageOps, ImageStat

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)


_FAKE_IP_NETS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("2001:2::/48"),
)


def _is_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in net for net in _FAKE_IP_NETS)


def is_safe_public_http_url(url: str) -> bool:
    """Validate that a URL uses http/https and does not target local/private networks."""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if (
        host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
        or host.endswith(".local")
        or host.endswith(".localhost")
        or host.endswith(".internal")
    ):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr.split("%")[0])
            if _is_fake_ip(ip):
                continue
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except Exception:
        # Allow DNS resolution to occur via proxy when system/custom proxy handles remote DNS
        return True
    return True


def load_image_from_bytes(data: bytes) -> Image.Image:
    """Load an image from raw bytes, fix EXIF orientation, and convert to RGB."""
    if not data:
        raise ValueError("图片数据为空")
    with Image.open(io.BytesIO(data)) as raw:
        transposed = ImageOps.exif_transpose(raw)
        if transposed.mode in ("RGBA", "LA") or (transposed.mode == "P" and "transparency" in transposed.info):
            rgba = transposed.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (18, 20, 28))
            bg.paste(rgba, mask=rgba.split()[-1])
            return bg
        return transposed.convert("RGB")


async def download_image_url(
    url: str,
    proxy: str | None = None,
    timeout: int = 20,
    referer: str | None = None,
) -> bytes:
    """Download remote image bytes safely."""
    clean_url = url.strip()
    if not is_safe_public_http_url(clean_url):
        raise ValueError("仅支持公开的 HTTP/HTTPS 图片链接")
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if referer:
        headers["Referer"] = referer
    elif "pximg.net" in clean_url:
        headers["Referer"] = "https://www.pixiv.net/"
    elif "e-hentai.org" in clean_url or "ehgt.org" in clean_url:
        headers["Referer"] = "https://e-hentai.org/"
    elif "exhentai.org" in clean_url:
        headers["Referer"] = "https://exhentai.org/"

    async with httpx.AsyncClient(
        proxy=proxy,
        timeout=timeout,
        follow_redirects=True,
        headers=headers,
    ) as client:
        resp = await client.get(clean_url)
        resp.raise_for_status()
        if len(resp.content) > 25 * 1024 * 1024:
            raise ValueError("远程图片体积超过 25MB 限制")
        return resp.content


def crop_normalized(img: Image.Image, x: float, y: float, w: float, h: float) -> Image.Image:
    """Crop an image using normalized [0..1] coordinates with safe minimum size."""
    width, height = img.size
    nx = max(0.0, min(1.0, float(x)))
    ny = max(0.0, min(1.0, float(y)))
    nw = max(0.01, min(1.0 - nx, float(w)))
    nh = max(0.01, min(1.0 - ny, float(h)))

    left = int(round(nx * width))
    top = int(round(ny * height))
    right = int(round((nx + nw) * width))
    bottom = int(round((ny + nh) * height))

    if right - left < 16:
        right = min(width, left + 16)
        left = max(0, right - 16)
    if bottom - top < 16:
        bottom = min(height, top + 16)
        top = max(0, bottom - 16)

    return img.crop((left, top, right, bottom))


def _is_uniform_strip(strip: Image.Image, tolerance: int) -> bool:
    """Return True when a 1px strip has low variance and near-uniform solid/near-solid color."""
    stat = ImageStat.Stat(strip)
    # Check max channel std-dev and span; uniform chat/phone screenshot bars are very flat
    if max(stat.stddev) > tolerance:
        return False
    extrema = stat.extrema
    max_span = max(hi - lo for lo, hi in extrema)
    return max_span <= tolerance * 2.2


def auto_trim_borders(img: Image.Image, tolerance: int = 16) -> tuple[Image.Image, dict[str, Any]]:
    """
    Detect and trim solid uniform screenshot borders (black/white/chat window bars)
    from all four edges without over-cropping real manga panels.
    """
    rgb = img.convert("RGB")
    width, height = rgb.size
    if width < 96 or height < 96:
        return rgb, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "trimmed": False}

    # Analyze on a downscaled copy for speed, then map back proportionally
    scale = min(1.0, 480.0 / max(width, height))
    sw = max(32, int(round(width * scale)))
    sh = max(32, int(round(height * scale)))
    small = rgb.resize((sw, sh), Image.Resampling.BILINEAR)

    # First check fast bounding box against corner color via ImageChops
    top = 0
    bottom = sh
    left = 0
    right = sw

    max_trim_y = int(sh * 0.42)
    max_trim_x = int(sw * 0.42)

    # Scan top edge
    ref_top = small.getpixel((sw // 2, 0))
    while top < max_trim_y and (bottom - top) > 48:
        row = small.crop((0, top, sw, top + 1))
        diff = ImageChops.difference(row, Image.new("RGB", (sw, 1), ref_top))
        if _is_uniform_strip(row, tolerance) and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5:
            top += 1
        else:
            break

    # Scan bottom edge
    ref_bottom = small.getpixel((sw // 2, sh - 1))
    while (sh - bottom) < max_trim_y and (bottom - top) > 48:
        row = small.crop((0, bottom - 1, sw, bottom))
        diff = ImageChops.difference(row, Image.new("RGB", (sw, 1), ref_bottom))
        if _is_uniform_strip(row, tolerance) and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5:
            bottom -= 1
        else:
            break

    # Scan left edge
    ref_left = small.getpixel((0, (top + bottom) // 2))
    while left < max_trim_x and (right - left) > 48:
        col = small.crop((left, top, left + 1, bottom))
        diff = ImageChops.difference(col, Image.new("RGB", (1, bottom - top), ref_left))
        if _is_uniform_strip(col, tolerance) and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5:
            left += 1
        else:
            break

    # Scan right edge
    ref_right = small.getpixel((sw - 1, (top + bottom) // 2))
    while (sw - right) < max_trim_x and (right - left) > 48:
        col = small.crop((right - 1, top, right, bottom))
        diff = ImageChops.difference(col, Image.new("RGB", (1, bottom - top), ref_right))
        if _is_uniform_strip(col, tolerance) and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5:
            right -= 1
        else:
            break

    nx = round(left / sw, 4)
    ny = round(top / sh, 4)
    nw = round((right - left) / sw, 4)
    nh = round((bottom - top) / sh, 4)

    trimmed = (left > 2 or top > 2 or (sw - right) > 2 or (sh - bottom) > 2) and nw >= 0.2 and nh >= 0.2
    if not trimmed:
        return rgb, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "trimmed": False}

    px_left = max(0, int(round(nx * width)))
    px_top = max(0, int(round(ny * height)))
    px_right = min(width, int(round((nx + nw) * width)))
    px_bottom = min(height, int(round((ny + nh) * height)))

    if px_right - px_left < 64 or px_bottom - px_top < 64:
        return rgb, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "trimmed": False}

    cropped = rgb.crop((px_left, px_top, px_right, px_bottom))
    return cropped, {"x": nx, "y": ny, "w": nw, "h": nh, "trimmed": True}


def prepare_search_image(img: Image.Image, max_side: int = 1600, quality: int = 90) -> bytes:
    """Resize oversized images and encode as clean JPEG under typical search engine limits."""
    work = img.convert("RGB")
    if max(work.size) > max_side:
        work.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    current_quality = quality
    while True:
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=current_quality, optimize=True)
        payload = buf.getvalue()
        if len(payload) <= 1_900_000 or current_quality <= 68:
            return payload
        current_quality -= 8


def save_thumbnail(img: Image.Image, dest: Path, max_size: tuple[int, int] = (320, 420)) -> None:
    """Save a crisp JPEG thumbnail to disk atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    thumb = img.convert("RGB")
    thumb.thumbnail(max_size, Image.Resampling.LANCZOS)
    tmp = dest.with_suffix(".tmp")
    thumb.save(tmp, format="JPEG", quality=86, optimize=True)
    tmp.replace(dest)


def _iter_image_pixels(img: Image.Image) -> Any:
    if hasattr(img, "get_flattened_data"):
        return img.get_flattened_data()
    return img.getdata()


def compute_visual_signature(img: Image.Image) -> dict[str, Any]:
    """Compute a fast 64-bit dHash + normalized 27-bin RGB histogram (<5ms)."""
    gray = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    pixels = list(_iter_image_pixels(gray))
    dhash = 0
    bit_idx = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            if pixels[base + col] > pixels[base + col + 1]:
                dhash |= 1 << bit_idx
            bit_idx += 1

    small_rgb = img.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    bins = [0.0] * 27
    for r, g, b in _iter_image_pixels(small_rgb):
        ri = min(2, r * 3 // 256)
        gi = min(2, g * 3 // 256)
        bi = min(2, b * 3 // 256)
        bins[ri * 9 + gi * 3 + bi] += 1.0
    norm = math.sqrt(sum(v * v for v in bins)) or 1.0
    hist = [v / norm for v in bins]
    return {"dhash": dhash, "hist": hist}


def visual_similarity_detail(sig_a: dict[str, Any], sig_b: dict[str, Any]) -> tuple[float, float, float]:
    """Return (combined, dhash_sim, hist_dot) 0-100 visual similarity components."""
    xor_val = int(sig_a["dhash"]) ^ int(sig_b["dhash"])
    hamming = xor_val.bit_count()
    dhash_sim = ((64 - hamming) / 64.0) * 100.0
    hist_dot = sum(a * b for a, b in zip(sig_a["hist"], sig_b["hist"])) * 100.0
    combined = round(0.65 * dhash_sim + 0.35 * hist_dot, 1)
    return combined, round(dhash_sim, 1), round(hist_dot, 1)


def visual_similarity(sig_a: dict[str, Any], sig_b: dict[str, Any]) -> float:
    """Return 0-100 visual similarity combining dHash Hamming distance and color cosine."""
    return visual_similarity_detail(sig_a, sig_b)[0]
