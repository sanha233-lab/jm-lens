"""Application configuration management with system proxy detection."""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.request
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.engines.common import extract_ehentai_cookies
from app.paths import get_data_dir

DEFAULT_ENGINES: dict[str, bool] = {
    "yandex": True,
    "ocr": True,
    "google_lens": True,
    "bing": True,
    "baidu": True,
    "saucenao": True,
    "ehentai": True,
    "vlm": True,
    "wd14": True,
    "animetrace": True,
}


def normalize_proxy_url(raw: str | None) -> str | None:
    """Normalize a proxy string into an explicit scheme://host:port URL."""
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if "://" not in cleaned:
        cleaned = f"http://{cleaned}"
    return cleaned


def detect_system_proxy() -> str | None:
    """Read OS/environment proxy settings cleanly on Windows and POSIX."""
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key)
        if val and val.strip():
            return normalize_proxy_url(val)

    proxies = urllib.request.getproxies()
    for key in ("https", "http", "all", "socks"):
        val = proxies.get(key)
        if val and val.strip():
            # Handle Windows per-protocol style like "http=127.0.0.1:7890"
            if "=" in val and "://" not in val:
                for part in val.split(";"):
                    if "=" in part:
                        _, addr = part.split("=", 1)
                        if addr.strip():
                            return normalize_proxy_url(addr)
            return normalize_proxy_url(val)
    return None


class AppConfig(BaseModel):
    """Persistent user configuration."""

    proxy_mode: Literal["system", "custom", "direct"] = "system"
    custom_proxy: str = ""
    engines: dict[str, bool] = Field(default_factory=lambda: dict(DEFAULT_ENGINES))
    saucenao_api_key: str = ""
    ehentai_cookies: str = ""
    use_exhentai: bool = False
    ascii2d_bovw: bool = True
    jm_domains: list[str] = Field(default_factory=list)
    jm_use_proxy: bool = True
    copy_format: Literal["digits", "jm_prefix"] = "digits"
    jm_web_base: str = "https://18comic.vip"
    request_timeout: int = Field(default=25, ge=5, le=120)
    search_mode: Literal["deep", "fast"] = "deep"
    vlm_provider: Literal["openai", "gemini"] = "openai"
    vlm_base_url: str = "https://api.openai.com/v1"
    vlm_api_key: str = ""
    vlm_model: str = "gpt-4o-mini"
    # Optional second model used only when the primary returns no parsable JSON (content
    # moderation often answers with prose instead). A slow but permissive model paired
    # with a fast strict one covers both: the fast path stays fast, refusals get retried.
    vlm_fallback_model: str = ""
    vlm_system_prompt: str = ""
    browser_executable: str = ""
    enable_page_verify: bool = True
    page_verify_top_n: int = Field(default=6, ge=1, le=12)
    page_verify_budget_sec: int = Field(default=75, ge=15, le=300)
    group_alt_versions: bool = True

    @field_validator("engines", mode="before")
    @classmethod
    def _merge_default_engines(cls, value: Any) -> dict[str, bool]:
        merged = dict(DEFAULT_ENGINES)
        if isinstance(value, dict):
            for k in DEFAULT_ENGINES:
                if k in value:
                    merged[k] = bool(value[k])
        return merged

    @field_validator("jm_domains", mode="before")
    @classmethod
    def _clean_domains(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            items = [part.strip() for part in value.replace(",", "\n").splitlines()]
        elif isinstance(value, list):
            items = [str(item).strip() for item in value]
        else:
            return []
        cleaned: list[str] = []
        for item in items:
            if not item:
                continue
            item = item.removeprefix("https://").removeprefix("http://").strip("/")
            if item and item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("jm_web_base", mode="before")
    @classmethod
    def _clean_web_base(cls, value: Any) -> str:
        raw = str(value or "https://18comic.vip").strip().rstrip("/")
        if not raw:
            return "https://18comic.vip"
        if not raw.startswith(("http://", "https://")):
            raw = f"https://{raw}"
        return raw

    @field_validator("ehentai_cookies", mode="before")
    @classmethod
    def _clean_ehentai_cookies(cls, value: Any) -> str:
        raw = str(value or "").strip()
        if not raw:
            return ""
        extracted, _ = extract_ehentai_cookies(raw)
        return extracted or raw

    @field_validator("browser_executable", mode="before")
    @classmethod
    def _clean_browser_executable(cls, value: Any) -> str:
        s = re.sub(r"[\ufeff\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", str(value or ""))
        return s.strip().strip('"').strip("'").strip()

    def resolve_proxy(self) -> str | None:
        """Return effective proxy URL based on proxy_mode."""
        if self.proxy_mode == "direct":
            return None
        if self.proxy_mode == "custom":
            return normalize_proxy_url(self.custom_proxy)
        return detect_system_proxy()

    def resolve_jm_proxy(self) -> str | None:
        """Return proxy URL to use for JMComic API requests."""
        if not self.jm_use_proxy:
            return None
        return self.resolve_proxy()


class ConfigManager:
    """Thread-safe configuration loader and saver."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._config_path = config_path or (get_data_dir() / "config.json")
        self._config: AppConfig | None = None

    @property
    def path(self) -> Path:
        return self._config_path

    def load(self) -> AppConfig:
        with self._lock:
            if self._config_path.exists():
                try:
                    raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                    self._config = AppConfig.model_validate(raw)
                except Exception:
                    self._config = AppConfig()
            else:
                self._config = AppConfig()
                self._write_locked(self._config)
            return self._config.model_copy(deep=True)

    def save(self, cfg: AppConfig) -> AppConfig:
        with self._lock:
            validated = AppConfig.model_validate(cfg.model_dump())
            self._write_locked(validated)
            self._config = validated
            return validated.model_copy(deep=True)

    def update(self, patch: dict[str, Any]) -> AppConfig:
        with self._lock:
            current = self.load().model_dump()
            for key, value in patch.items():
                if key == "engines" and isinstance(value, dict):
                    merged_engines = dict(current.get("engines", DEFAULT_ENGINES))
                    merged_engines.update({k: bool(v) for k, v in value.items() if k in DEFAULT_ENGINES})
                    current["engines"] = merged_engines
                elif key in current:
                    current[key] = value
            updated = AppConfig.model_validate(current)
            return self.save(updated)

    def _write_locked(self, cfg: AppConfig) -> None:
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._config_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(cfg.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self._config_path)
