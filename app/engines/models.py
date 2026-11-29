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
    "wd14",
    "animetrace",
]
ClueKind = Literal["title", "title_tw", "title_cn", "author", "author_title", "circle", "tag_fallback"]


class ExtractedClue(BaseModel):
    """Search query clue distilled from upstream metadata."""

    query: str
    kind: ClueKind = "title"
    weight: float = 1.0
    source_engine: str = ""
    source_engines: list[str] = Field(default_factory=list)
    label: str = ""


class PageMatchInfo(BaseModel):
    """Result of inner-page content verification against a JMComic candidate."""

    verified: bool = False
    method: Literal["visual", "ocr", "vlm", "none"] = "none"
    chapter_id: str = ""
    page_index: int = 0
    total_pages: int = 0
    scanned_pages: int = 0
    inliers: int = 0
    confidence: float = 0.0
    match_thumb_url: str = ""
    note: str = ""


class AltVersion(BaseModel):
    """Sibling edition of the same comic work collapsed beneath a primary card."""

    album_id: str
    title: str
    author: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    page_count: int | None = None
    score: float = 0.0
    match_reasons: list[str] = Field(default_factory=list)
    matched_queries: list[str] = Field(default_factory=list)
    edition_label: str = ""
    cover_url: str = ""
    web_url: str = ""
    is_favorite: bool = False
    is_fallback: bool = False
    page_match: PageMatchInfo | None = None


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
    edition_label: str = ""
    # Raw (pre-clamp) weight of the strongest clue this candidate matched. Scoring
    # clamps clue weights to 1.15 so every confident clue counts the same, which
    # erases a real 1.318-vs-1.239 difference. Keeping the raw value lets ties be
    # broken by clue confidence instead of by edition labels.
    best_clue_weight: float = 0.0
    page_match: PageMatchInfo | None = None
    alt_versions: list[AltVersion] = Field(default_factory=list)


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
