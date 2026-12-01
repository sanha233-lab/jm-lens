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
from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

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
    """Return True when a 1px strip has low variance and near-solid uniform color."""
    stat = ImageStat.Stat(strip)
    if max(stat.stddev) > tolerance:
        return False
    max_span = max(hi - lo for lo, hi in stat.extrema)
    return max_span <= tolerance * 2.2


def _is_neutral_chrome_color(rgb: tuple[int, int, int] | list[float]) -> bool:
    luma = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    sat = max(rgb) - min(rgb)
    return (luma < 125 and sat <= 18) or luma > 246


def _is_viewer_bar_row(row_rgb: Image.Image, bg_rgb: tuple[int, int, int]) -> bool:
    """
    Return True for phone screenshot top/bottom chrome rows whose background is dark/mid-grey/white
    while allowing <=30% small status icons, counters, or playback buttons.
    """
    if not _is_neutral_chrome_color(bg_rgb):
        return False
    pixels = list(_iter_image_pixels(row_rgb))
    if not pixels:
        return False
    r0, g0, b0 = bg_rgb
    close_count = sum(
        1 for r, g, b in pixels if abs(r - r0) <= 26 and abs(g - g0) <= 26 and abs(b - b0) <= 26
    )
    return (close_count / len(pixels)) >= 0.70


def _sample_edge_bg(small: Image.Image, y: int) -> tuple[int, int, int]:
    sw = small.width
    px_a = small.getpixel((max(0, sw // 6), y))
    px_b = small.getpixel((sw // 2, y))
    px_c = small.getpixel((min(sw - 1, (sw * 5) // 6), y))
    return min((px_a, px_b, px_c), key=lambda c: c[0] + c[1] + c[2])


def auto_trim_borders(img: Image.Image, tolerance: int = 16) -> tuple[Image.Image, dict[str, Any]]:
    """
    Detect and trim solid uniform borders and mobile viewer status/control bars
    from all four edges without over-cropping real manga panels.
    """
    rgb = img.convert("RGB")
    width, height = rgb.size
    if width < 96 or height < 96:
        return rgb, {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0, "trimmed": False}

    scale = min(1.0, 480.0 / max(width, height))
    sw = max(32, int(round(width * scale)))
    sh = max(32, int(round(height * scale)))
    small = rgb.resize((sw, sh), Image.Resampling.BILINEAR)

    top = 0
    bottom = sh
    left = 0
    right = sw

    max_trim_y = int(sh * 0.42)
    max_trim_x = int(sw * 0.42)

    def _scan_vertical(start_y: int, step: int, limit_steps: int) -> int:
        ref = _sample_edge_bg(small, start_y)
        start_luma = 0.299 * ref[0] + 0.587 * ref[1] + 0.114 * ref[2]
        start_dark = start_luma < 125 and (max(ref) - min(ref)) <= 18
        start_white = start_luma > 246
        allow_viewer_chrome = (height / max(1, width) >= 1.35) and (start_dark or start_white)
        last_good = start_y
        miss_streak = 0
        for step_idx in range(limit_steps):
            y = start_y + step * step_idx
            if step > 0 and (bottom - y) <= 48:
                break
            if step < 0 and (y - top + 1) <= 48:
                break
            row = small.crop((0, y, sw, y + 1))
            row_mean = ImageStat.Stat(row).mean
            row_luma = 0.299 * row_mean[0] + 0.587 * row_mean[1] + 0.114 * row_mean[2]
            row_sat = max(row_mean) - min(row_mean)
            diff = ImageChops.difference(row, Image.new("RGB", (sw, 1), ref))
            is_unif = _is_uniform_strip(row, tolerance)
            uniform_ok = is_unif and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5
            same_polarity_neutral = (start_dark and row_luma < 125 and row_sat <= 18) or (start_white and row_luma > 246)
            neutral_unif = allow_viewer_chrome and is_unif and same_polarity_neutral
            viewer_ok = allow_viewer_chrome and _is_viewer_bar_row(row, ref)
            # Hit a uniform opposite-polarity page edge (e.g., white manga page border after dark viewer chrome) -> stop immediately
            if start_dark and is_unif and row_luma > 205:
                break
            if start_white and is_unif and row_luma < 60:
                break
            if neutral_unif:
                ref = (int(round(row_mean[0])), int(round(row_mean[1])), int(round(row_mean[2])))
            if uniform_ok or neutral_unif or viewer_ok:
                miss_streak = 0
                last_good = y + (1 if step > 0 else 0)
            elif allow_viewer_chrome and miss_streak < 8:
                miss_streak += 1
            else:
                break
        return last_good

    top = _scan_vertical(0, 1, max_trim_y)
    bottom = _scan_vertical(sh - 1, -1, max_trim_y)

    ref_left = small.getpixel((0, (top + bottom) // 2))
    while left < max_trim_x and (right - left) > 48:
        col = small.crop((left, top, left + 1, bottom))
        diff = ImageChops.difference(col, Image.new("RGB", (1, bottom - top), ref_left))
        if _is_uniform_strip(col, tolerance) and max(ImageStat.Stat(diff).mean) <= tolerance * 1.5:
            left += 1
        else:
            break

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


def trim_ai_watermark_corner(img: Image.Image) -> Image.Image:
    """Remove bottom watermark banner strip (e.g. AI generation badges) cleanly."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    if h < 240:
        return rgb
    return rgb.crop((0, 0, w, int(h * 0.93)))


def erase_text_regions(
    img: Image.Image,
    norm_boxes: list[tuple[float, float, float, float]],
    pad_ratio: float = 0.008,
) -> tuple[Image.Image, bool]:
    """Erase localized scanlation/dialogue text boxes using surrounding bubble/background color."""
    rgb = img.convert("RGB")
    out = rgb.copy()
    w, h = rgb.size
    if min(w, h) < 120 or not norm_boxes:
        return out, False

    valid_boxes: list[tuple[float, float, float, float]] = []
    total_area = 0.0
    for raw_box in norm_boxes:
        if len(raw_box) < 4:
            continue
        x0 = max(0.0, min(1.0, float(raw_box[0])))
        y0 = max(0.0, min(1.0, float(raw_box[1])))
        x1 = max(0.0, min(1.0, float(raw_box[2])))
        y1 = max(0.0, min(1.0, float(raw_box[3])))
        if x1 <= x0 or y1 <= y0:
            continue
        area = (x1 - x0) * (y1 - y0)
        if area > 0.22:
            continue
        valid_boxes.append((x0, y0, x1, y1))
        total_area += area

    if total_area <= 0.0 or total_area > 0.35 or not valid_boxes:
        return out, False

    pad = max(3, int(round(max(w, h) * pad_ratio)))
    draw = ImageDraw.Draw(out)
    erased = False
    for x0, y0, x1, y1 in valid_boxes:
        px0 = max(0, int(round(x0 * w)) - pad)
        py0 = max(0, int(round(y0 * h)) - pad)
        px1 = min(w, int(round(x1 * w)) + pad)
        py1 = min(h, int(round(y1 * h)) + pad)
        if px1 - px0 < 4 or py1 - py0 < 4:
            continue

        ring = 3
        rx0 = max(0, px0 - ring)
        ry0 = max(0, py0 - ring)
        rx1 = min(w, px1 + ring)
        ry1 = min(h, py1 + ring)
        ring_pixels: list[tuple[int, int, int]] = []
        for strip_box in (
            (rx0, ry0, rx1, py0),
            (rx0, py1, rx1, ry1),
            (rx0, py0, px0, py1),
            (px1, py0, rx1, py1),
        ):
            if strip_box[2] > strip_box[0] and strip_box[3] > strip_box[1]:
                ring_pixels.extend(_iter_image_pixels(rgb.crop(strip_box)))

        if ring_pixels:
            rs = sorted(p[0] for p in ring_pixels)
            gs = sorted(p[1] for p in ring_pixels)
            bs = sorted(p[2] for p in ring_pixels)
            mid = len(ring_pixels) // 2
            med_r, med_g, med_b = rs[mid], gs[mid], bs[mid]
            luma = 0.299 * med_r + 0.587 * med_g + 0.114 * med_b
            fill_color = (255, 255, 255) if luma >= 185.0 else (med_r, med_g, med_b)
        else:
            fill_color = (255, 255, 255)

        draw.rectangle([px0, py0, px1, py1], fill=fill_color)
        erased = True

    return out, erased


def generate_panel_subcrops(img: Image.Image, max_crops: int = 3) -> list[tuple[str, Image.Image]]:
    """
    Split a full manga page or illustration into high-signal sub-crops for redundant visual search.
    """
    rgb = img.convert("RGB")
    w, h = rgb.size
    if min(w, h) < 220 or max_crops <= 0:
        return []

    gray = rgb.convert("L")
    scale = min(1.0, 480.0 / max(w, h))
    sw = max(32, int(round(w * scale)))
    sh = max(32, int(round(h * scale)))
    small_gray = gray.resize((sw, sh), Image.Resampling.BILINEAR)

    gutter_rows: list[bool] = []
    for y in range(sh):
        row = small_gray.crop((0, y, sw, y + 1))
        st = ImageStat.Stat(row)
        lo, hi = st.extrema[0]
        gutter_rows.append(st.stddev[0] <= 8.0 and (hi - lo) <= 22)

    bands: list[tuple[int, int]] = []
    in_run = False
    band_start = 0
    gutter_start = 0
    min_gutter_run = 4

    for y, is_g in enumerate(gutter_rows):
        if is_g:
            if not in_run:
                in_run = True
                gutter_start = y
        else:
            if in_run and (y - gutter_start) >= min_gutter_run:
                if gutter_start > band_start:
                    bands.append((band_start, gutter_start))
                band_start = y
            in_run = False
    if band_start < sh:
        end_y = gutter_start if (in_run and (sh - gutter_start) >= min_gutter_run) else sh
        if end_y > band_start:
            bands.append((band_start, end_y))

    candidates: list[tuple[str, Image.Image]] = []
    panel_boxes: list[tuple[float, int, Image.Image]] = []

    def _split_vertical_band(b0: int, b1: int, py0: int, py1: int) -> bool:
        """Split a wide horizontal band along an interior vertical gutter if present."""
        if w < 360 or w / max(1, py1 - py0) < 1.15:
            return False
        x_start = int(sw * 0.25)
        x_end = int(sw * 0.75)
        best_run: tuple[int, int] | None = None
        cur_start = 0
        in_vg = False
        for x in range(x_start, x_end):
            col = small_gray.crop((x, b0, x + 1, b1))
            st = ImageStat.Stat(col)
            lo, hi = st.extrema[0]
            if st.stddev[0] <= 8.0 and (hi - lo) <= 22:
                if not in_vg:
                    in_vg = True
                    cur_start = x
            else:
                if in_vg and (x - cur_start) >= 4:
                    if best_run is None or (x - cur_start) > (best_run[1] - best_run[0]):
                        best_run = (cur_start, x)
                in_vg = False
        if in_vg and (x_end - cur_start) >= 4:
            if best_run is None or (x_end - cur_start) > (best_run[1] - best_run[0]):
                best_run = (cur_start, x_end)
        if best_run is None:
            return False

        vx0 = max(0, int(round(best_run[0] / sw * w)))
        vx1 = min(w, int(round(best_run[1] / sw * w)))
        split_added = False
        for x_l, x_r, sx_l, sx_r in ((0, vx0, 0, best_run[0]), (vx1, w, best_run[1], sw)):
            if (x_r - x_l) < 180 or (py1 - py0) < 180 or sx_r <= sx_l:
                continue
            cell_std = ImageStat.Stat(small_gray.crop((sx_l, b0, sx_r, b1))).stddev[0]
            if cell_std < 14.0:
                continue
            area_cell = ((b1 - b0) / sh) * ((sx_r - sx_l) / sw)
            panel_boxes.append((cell_std * area_cell, py0, rgb.crop((x_l, py0, x_r, py1))))
            split_added = True
        return split_added

    for b0, b1 in bands:
        area_frac = (b1 - b0) / sh
        if area_frac < 0.14 or area_frac > 0.85:
            continue
        py0 = max(0, int(round(b0 / sh * h)))
        py1 = min(h, int(round(b1 / sh * h)))
        if (py1 - py0) < 180 or w < 180:
            continue
        band_std = ImageStat.Stat(small_gray.crop((0, b0, sw, b1))).stddev[0]
        if band_std < 14.0:
            continue
        if not _split_vertical_band(b0, b1, py0, py1):
            panel_boxes.append((band_std * area_frac, py0, rgb.crop((0, py0, w, py1))))

    if len(panel_boxes) < 2 and w >= 360 and h >= 200:
        _split_vertical_band(0, sh, 0, h)

    if len(panel_boxes) >= 2:
        panel_boxes.sort(key=lambda item: -item[0])
        take_n = max_crops if len(panel_boxes) >= 3 else 2
        for idx, (_, _, crop_img) in enumerate(panel_boxes[:take_n], start=1):
            candidates.append((f"panel_{idx}", crop_img))
    elif h / max(1, w) >= 1.25:
        candidates.append(("upper_half", rgb.crop((0, 0, w, int(h * 0.55)))))
        candidates.append(("lower_half", rgb.crop((0, int(h * 0.45), w, h))))
    else:
        candidates.append(("top_half", rgb.crop((0, 0, w, int(h * 0.54)))))
        candidates.append(("bottom_left", rgb.crop((0, int(h * 0.46), int(w * 0.58), h))))
        candidates.append(("bottom_right", rgb.crop((int(w * 0.42), int(h * 0.46), w, h))))

    if len(candidates) < max_crops and h >= 240:
        candidates.append(("watermark_trimmed", trim_ai_watermark_corner(rgb)))

    valid = [(name, c) for name, c in candidates if min(c.size) >= 160]
    return valid[:max_crops]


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
