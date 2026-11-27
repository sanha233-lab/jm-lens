"""Path resolution for development and PyInstaller frozen bundles."""

from __future__ import annotations

import sys
from pathlib import Path


def get_bundle_dir() -> Path:
    """Return directory containing bundled read-only assets (e.g. web/)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_app_dir() -> Path:
    """Return directory alongside the executable (or project root in dev)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Return portable writable data directory next to the executable."""
    data_dir = get_app_dir() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "thumbs").mkdir(parents=True, exist_ok=True)
    return data_dir


def get_thumbs_dir() -> Path:
    """Return directory for cached query and JM cover thumbnails."""
    thumbs_dir = get_data_dir() / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    return thumbs_dir


def get_models_dir() -> Path:
    """Return portable directory for optional local inference models."""
    models_dir = get_data_dir() / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    return models_dir


def get_web_dir() -> Path:
    """Return directory containing frontend static assets."""
    return get_bundle_dir() / "web"
