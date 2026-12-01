"""Unit tests for image preprocessing, cropping, and URL safety."""

import io

from PIL import Image, ImageDraw

from app.image_utils import (
    auto_trim_borders,
    compute_visual_signature,
    crop_normalized,
    is_safe_public_http_url,
    load_image_from_bytes,
    prepare_search_image,
    visual_similarity,
)


def _make_bordered_png() -> bytes:
    img = Image.new("RGB", (400, 500), (8, 8, 8))
    draw = ImageDraw.Draw(img)
    # Inner colorful panel at x=[60..340], y=[90..410]
    for y in range(90, 410, 16):
        color = (220, 90, 120) if (y // 16) % 2 == 0 else (60, 130, 210)
        draw.rectangle([60, y, 340, min(410, y + 14)], fill=color)
    draw.ellipse([120, 150, 280, 330], fill=(245, 220, 140), outline=(20, 20, 20), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_load_rgba_and_crop_normalized():
    rgba = Image.new("RGBA", (200, 100), (255, 0, 0, 128))
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    loaded = load_image_from_bytes(buf.getvalue())
    assert loaded.mode == "RGB"
    assert loaded.size == (200, 100)

    cropped = crop_normalized(loaded, 0.25, 0.2, 0.5, 0.5)
    assert cropped.size == (100, 50)


def test_auto_trim_borders_removes_solid_margins():
    raw = _make_bordered_png()
    img = load_image_from_bytes(raw)
    trimmed, box = auto_trim_borders(img)
    assert box["trimmed"] is True
    assert trimmed.size[0] < 320
    assert trimmed.size[1] < 380
    assert trimmed.size[0] >= 250
    assert trimmed.size[1] >= 290


def test_auto_trim_keeps_full_artwork_unbordered():
    art = Image.new("RGB", (300, 300), (240, 240, 240))
    draw = ImageDraw.Draw(art)
    for x in range(0, 300, 20):
        draw.line([(x, 0), (300 - x, 300)], fill=(30, 30, 40), width=3)
    trimmed, box = auto_trim_borders(art)
    assert box["trimmed"] is False
    assert trimmed.size == (300, 300)


def test_prepare_search_image_resizes_large_inputs():
    big = Image.new("RGB", (3200, 2400), (100, 150, 200))
    jpeg_bytes = prepare_search_image(big, max_side=1600)
    out = Image.open(io.BytesIO(jpeg_bytes))
    assert max(out.size) == 1600
    assert len(jpeg_bytes) < 1_900_000


def test_is_safe_public_http_url_blocks_private_hosts():
    assert is_safe_public_http_url("https://saucenao.com/images/sample.jpg") is True
    assert is_safe_public_http_url("http://127.0.0.1:8080/secret") is False
    assert is_safe_public_http_url("http://localhost/admin") is False
    assert is_safe_public_http_url("http://192.168.1.10/a.jpg") is False
    assert is_safe_public_http_url("file:///C:/Windows/System32") is False


def test_visual_signature_similarity_distinguishes_images():
    img_a = Image.new("RGB", (240, 320), (20, 30, 50))
    da = ImageDraw.Draw(img_a)
    da.rectangle([20, 30, 220, 140], fill=(240, 80, 100))
    da.ellipse([60, 160, 180, 280], fill=(250, 220, 90))

    # Recompressed JPEG copy of img_a
    buf = io.BytesIO()
    img_a.save(buf, format="JPEG", quality=75)
    img_a_recomp = Image.open(io.BytesIO(buf.getvalue()))

    # Very different image
    img_b = Image.new("RGB", (240, 320), (240, 240, 240))
    db = ImageDraw.Draw(img_b)
    db.rectangle([0, 0, 120, 320], fill=(10, 10, 10))
    db.line([(0, 320), (240, 0)], fill=(30, 180, 90), width=12)

    sig_a = compute_visual_signature(img_a)
    sig_a2 = compute_visual_signature(img_a_recomp)
    sig_b = compute_visual_signature(img_b)

    assert visual_similarity(sig_a, sig_a2) >= 90.0
    assert visual_similarity(sig_a, sig_b) < 65.0


def test_auto_trim_strips_ios_viewer_bars_with_icons():
    from app.image_utils import generate_panel_subcrops

    # Tall phone screenshot: dark chrome top (0..120) & bottom (880..1000) containing bright UI icons/buttons
    shot = Image.new("RGB", (400, 1000), (8, 8, 10))
    draw = ImageDraw.Draw(shot)
    # Top status clock & counter text
    draw.rectangle([30, 22, 95, 38], fill=(240, 240, 240))
    draw.rectangle([180, 75, 220, 88], fill=(200, 200, 200))
    # Main manga panels with gutter around y=500..520
    draw.rectangle([0, 125, 400, 495], fill=(248, 248, 248))
    draw.rectangle([40, 160, 360, 460], fill=(35, 35, 45))
    draw.rectangle([0, 525, 400, 875], fill=(248, 248, 248))
    draw.ellipse([70, 560, 330, 830], fill=(20, 20, 30))
    # Bottom thin progress bar + playback buttons
    draw.rectangle([40, 915, 360, 922], fill=(220, 220, 220))
    draw.rectangle([60, 955, 84, 975], fill=(230, 230, 230))
    draw.rectangle([310, 955, 336, 975], fill=(230, 230, 230))

    trimmed, box = auto_trim_borders(shot)
    assert box["trimmed"] is True
    assert trimmed.height < 800
    assert trimmed.height >= 700

    subcrops = generate_panel_subcrops(trimmed, max_crops=3)
    assert len(subcrops) >= 2
    assert all(min(crop.size) >= 160 for _, crop in subcrops)


def test_generate_panel_subcrops_splits_vertical_gutters_in_grid():
    from app.image_utils import generate_panel_subcrops

    # Construct a 2x2 manga grid (720x1000) with crisp horizontal & vertical gutters
    page = Image.new("RGB", (720, 1000), (255, 255, 255))
    draw = ImageDraw.Draw(page)
    boxes = [
        (20, 20, 330, 460),
        (390, 20, 700, 460),
        (20, 540, 330, 980),
        (390, 540, 700, 980),
    ]
    for idx, (x0, y0, x1, y1) in enumerate(boxes):
        draw.rectangle([x0, y0, x1, y1], fill=(242, 242, 242), outline=(20, 20, 20), width=4)
        for step in range(20, 240, 24):
            draw.line([(x0 + step, y0 + 20), (x1 - 20, y0 + step + 40)], fill=(30 + idx * 35, 40, 60), width=4)
            draw.ellipse([x0 + 40, y0 + 80, x0 + 180, y0 + 220], outline=(10, 10, 10), width=3)

    subcrops = generate_panel_subcrops(page, max_crops=3)
    assert len(subcrops) == 3
    for name, crop in subcrops:
        assert name.startswith("panel_")
        assert crop.width < 420
        assert crop.height < 540
        assert min(crop.size) >= 160


def test_erase_text_regions_cleans_bubbles_and_guards_oversized_boxes():
    from app.image_utils import erase_text_regions

    panel = Image.new("RGB", (400, 400), (180, 180, 180))
    draw = ImageDraw.Draw(panel)
    # Bright white speech bubble with dark text lines inside (0.1..0.35, 0.1..0.25)
    draw.rectangle([25, 25, 160, 115], fill=(252, 252, 252))
    draw.rectangle([48, 48, 132, 92], fill=(20, 20, 20))
    # Dark scene box with white text lines inside (0.6..0.85, 0.6..0.72)
    draw.rectangle([220, 220, 360, 310], fill=(32, 34, 42))
    draw.rectangle([248, 248, 332, 282], fill=(240, 240, 240))

    cleaned, changed = erase_text_regions(panel, [(0.1, 0.1, 0.35, 0.25), (0.6, 0.6, 0.85, 0.72)])
    assert changed is True
    assert cleaned.getpixel((90, 70)) == (255, 255, 255)
    dark_r, dark_g, dark_b = cleaned.getpixel((290, 265))
    assert max(dark_r, dark_g, dark_b) < 70

    # Oversized (>22% area) single box must be skipped to avoid erasing cover art
    untouched, skipped = erase_text_regions(panel, [(0.1, 0.1, 0.8, 0.8)])
    assert skipped is False
    assert untouched.getpixel((90, 70)) == (20, 20, 20)

