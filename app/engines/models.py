"""Pydantic data models shared across engines, JM matcher, API, and storage."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class UpstreamHit(BaseModel):
    """Normalized result item from an upstream reverse image search engine."""

    engine: str
    title: str = ""
    title_jp: str = ""
    author: str = ""
    circle: str = ""
    material: str = ""
    characters: str = ""
    similarity: float | None = None
    url: str = ""
    ext_urls: list[str] = Field(default_factory=list)
    thumbnail: str = ""
    source_site: str = ""
    tags: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class EngineResult(BaseModel):
    """Execution summary and hits for a single upstream search engine."""

    engine: str
    status: Literal["ok", "empty", "error", "skipped"] = "ok"
    elapsed_ms: int = 0
    hits: list[UpstreamHit] = Field(default_factory=list)
    search_url: str = ""
    error_message: str = ""
    hint: str = ""


EngineName = Literal[
    "yandex",
    "ocr",
    "google_lens",
    "bing",
    "baidu",
    "saucenao",
    "ehentai",
    "ascii2d",
    "iqdb",
    "vlm",
]
ClueKind = Literal["title", "title_tw", "title_cn", "author", "author_title", "circle", "tag_fallback"]


class ExtractedClue(BaseModel):
    """Search query clue distilled from upstream metadata."""

    query: str
    kind: ClueKind = "title"
    weight: float = 1.0
    source_engine: str = ""
    label: str = ""


class JmCandidate(BaseModel):
    """Matched JMComic album candidate with composite relevance score."""

    album_id: str
    title: str
    author: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    page_count: int | None = None
    score: float = 0.0
    match_reasons: list[str] = Field(default_factory=list)
    matched_queries: list[str] = Field(default_factory=list)
    cover_url: str = ""
    web_url: str = ""
    is_favorite: bool = False
    is_fallback: bool = False


class SearchPayload(BaseModel):
    """Complete search output persisted to history and returned via SSE/REST."""

    job_id: str
    history_id: str = ""
    created_at: str = ""
    thumb_path: str = ""
    source_label: str = ""
    crop: dict[str, Any] | None = None
    engine_results: list[EngineResult] = Field(default_factory=list)
    clues: list[ExtractedClue] = Field(default_factory=list)
    jm_candidates: list[JmCandidate] = Field(default_factory=list)
