"""Generate application icon and package JM Lens into a Windows standalone .exe via PyInstaller."""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT_DIR / "assets"
ICON_PATH = ASSETS_DIR / "icon.ico"


def generate_icon(dest: Path) -> Path:
    """Create a multi-resolution crisp dark obsidian + vermilion lens icon."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    margin = 24
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=110,
        fill=(14, 17, 27, 255),
        outline=(44, 50, 72, 255),
        width=8,
    )

    draw.rounded_rectangle(
        [102, 86, 338, 396],
        radius=24,
        fill=(24, 29, 44, 255),
        outline=(68, 76, 104, 255),
        width=6,
    )
    draw.line([(132, 146), (275, 146)], fill=(110, 120, 152, 255), width=12)
    draw.line([(132, 190), (242, 190)], fill=(86, 95, 124, 255), width=10)

    cx, cy, r = 292, 278, 108
    angle = math.radians(45)
    hx1 = int(cx + (r - 6) * math.cos(angle))
    hy1 = int(cy + (r - 6) * math.sin(angle))
    hx2 = int(cx + (r + 102) * math.cos(angle))
    hy2 = int(cy + (r + 102) * math.sin(angle))
    draw.line([(hx1, hy1), (hx2, hy2)], fill=(255, 112, 89, 255), width=34)
    draw.ellipse([hx2 - 17, hy2 - 17, hx2 + 17, hy2 + 17], fill=(255, 122, 89, 255))

    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(18, 22, 34, 240), outline=(255, 77, 109, 255), width=22)
    draw.arc([cx - r + 26, cy - r + 26, cx + r - 26, cy + r - 26], start=205, end=275, fill=(255, 185, 196, 200), width=10)

    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    img.save(dest, format="ICO", sizes=sizes)
    return dest


def build_exe() -> int:
    icon_file = generate_icon(ICON_PATH)
    dist_dir = ROOT_DIR / "dist"
    data_dir = dist_dir / "JMLens" / "data"
    backup_root: Path | None = None
    backup_data: Path | None = None

    if data_dir.is_dir():
        backup_root = Path(tempfile.mkdtemp(prefix="jmlens_data_backup_"))
        backup_data = backup_root / "data"
        shutil.copytree(data_dir, backup_data)
        print(f"Backed up existing portable data to: {backup_data}")

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "JMLens",
        "--icon",
        str(icon_file),
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(ROOT_DIR / "build"),
        "--specpath",
        str(ROOT_DIR),
        "--add-data",
        f"{ROOT_DIR / 'web'};web",
        "--collect-all",
        "webview",
        "--collect-all",
        "curl_cffi",
        "--collect-all",
        "jmcomic",
        "--collect-all",
        "PicImageSearch",
        "--collect-all",
        "zhconv",
        "--collect-all",
        "rapidocr_onnxruntime",
        "--collect-all",
        "onnxruntime",
        "--collect-all",
        "playwright",
        "--hidden-import",
        "playwright.async_api",
        "--hidden-import",
        "clr_loader",
        "--hidden-import",
        "pythonnet",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.lifespan.on",
        str(ROOT_DIR / "app" / "main.py"),
    ]
    try:
        print("Running:", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
        return proc.returncode
    finally:
        if backup_data and backup_data.is_dir():
            target_dir = dist_dir / "JMLens" / "data"
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            shutil.copytree(backup_data, target_dir)
            print(f"Restored portable data to: {target_dir}")
        if backup_root and backup_root.exists():
            shutil.rmtree(backup_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(build_exe())
