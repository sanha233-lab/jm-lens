"""SQLite storage for portable search history and favorite albums."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.paths import get_data_dir, get_thumbs_dir


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class StorageManager:
    """Thread-safe SQLite repository for search history and favorites."""

    def __init__(
        self,
        db_path: Path | None = None,
        thumbs_dir: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._db_path = db_path or (get_data_dir() / "jm_lens.db")
        self._thumbs_dir = thumbs_dir or get_thumbs_dir()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS history (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    thumb_path TEXT,
                    source_label TEXT,
                    crop_json TEXT,
                    top_jm_id TEXT,
                    top_jm_title TEXT,
                    jm_count INTEGER NOT NULL DEFAULT 0,
                    upstream_count INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_history_created_at
                ON history (created_at DESC);
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS favorites (
                    album_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    author TEXT,
                    category TEXT,
                    tags_json TEXT NOT NULL,
                    cover_local TEXT,
                    note TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_favorites_created_at
                ON favorites (created_at DESC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def save_history(
        self,
        history_id: str,
        thumb_filename: str | None,
        source_label: str,
        crop_info: dict[str, Any] | None,
        top_jm_id: str | None,
        top_jm_title: str | None,
        jm_count: int,
        upstream_count: int,
        payload: dict[str, Any],
        created_at: str | None = None,
    ) -> dict[str, Any]:
        ts = created_at or utc_now_iso()
        crop_json = json.dumps(crop_info, ensure_ascii=False) if crop_info else None
        payload_json = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO history (
                    id, created_at, thumb_path, source_label, crop_json,
                    top_jm_id, top_jm_title, jm_count, upstream_count, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    history_id,
                    ts,
                    thumb_filename,
                    source_label,
                    crop_json,
                    top_jm_id,
                    top_jm_title,
                    jm_count,
                    upstream_count,
                    payload_json,
                ),
            )
            self._conn.commit()
        return {
            "id": history_id,
            "created_at": ts,
            "thumb_path": thumb_filename,
            "source_label": source_label,
            "crop": crop_info,
            "top_jm_id": top_jm_id,
            "top_jm_title": top_jm_title,
            "jm_count": jm_count,
            "upstream_count": upstream_count,
        }

    def list_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, created_at, thumb_path, source_label, crop_json,
                       top_jm_id, top_jm_title, jm_count, upstream_count
                FROM history
                ORDER BY created_at DESC
                LIMIT ?;
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            crop = None
            if row["crop_json"]:
                try:
                    crop = json.loads(row["crop_json"])
                except Exception:
                    crop = None
            items.append(
                {
                    "id": row["id"],
                    "created_at": row["created_at"],
                    "thumb_path": row["thumb_path"],
                    "source_label": row["source_label"],
                    "crop": crop,
                    "top_jm_id": row["top_jm_id"],
                    "top_jm_title": row["top_jm_title"],
                    "jm_count": row["jm_count"],
                    "upstream_count": row["upstream_count"],
                }
            )
        return items

    def get_history(self, history_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM history WHERE id = ?;",
                (history_id,),
            ).fetchone()
        if not row:
            return None
        payload = json.loads(row["payload_json"])
        crop = json.loads(row["crop_json"]) if row["crop_json"] else None
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "thumb_path": row["thumb_path"],
            "source_label": row["source_label"],
            "crop": crop,
            "top_jm_id": row["top_jm_id"],
            "top_jm_title": row["top_jm_title"],
            "jm_count": row["jm_count"],
            "upstream_count": row["upstream_count"],
            "payload": payload,
        }

    def delete_history(self, history_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT thumb_path, payload_json FROM history WHERE id = ?;",
                (history_id,),
            ).fetchone()
            if not row:
                return False
            self._conn.execute("DELETE FROM history WHERE id = ?;", (history_id,))
            self._conn.commit()
            thumb_name = row["thumb_path"]
            match_names = self._extract_match_thumb_names(row["payload_json"])
        self._cleanup_query_thumb(thumb_name)
        for mname in match_names:
            self._cleanup_match_thumb(mname)
        return True

    def clear_history(self) -> int:
        with self._lock:
            rows = self._conn.execute("SELECT thumb_path, payload_json FROM history;").fetchall()
            thumb_names = [row["thumb_path"] for row in rows if row["thumb_path"]]
            match_names: list[str] = []
            for row in rows:
                match_names.extend(self._extract_match_thumb_names(row["payload_json"]))
            cur = self._conn.execute("DELETE FROM history;")
            deleted = cur.rowcount or 0
            self._conn.commit()
        for thumb_name in thumb_names:
            self._cleanup_query_thumb(thumb_name)
        for mname in set(match_names):
            self._cleanup_match_thumb(mname)
        return deleted

    @staticmethod
    def _extract_match_thumb_names(payload_json: str | None) -> list[str]:
        if not payload_json:
            return []
        try:
            payload = json.loads(payload_json)
        except Exception:
            return []
        out: list[str] = []

        def _collect(pm: Any) -> None:
            if isinstance(pm, dict):
                url = str(pm.get("match_thumb_url") or "")
                if url.startswith("/api/thumb/"):
                    fname = Path(url.removeprefix("/api/thumb/")).name
                    if fname.startswith("match_"):
                        out.append(fname)

        for cand in payload.get("jm_candidates", []) or []:
            if isinstance(cand, dict):
                _collect(cand.get("page_match"))
                for alt in cand.get("alt_versions", []) or []:
                    if isinstance(alt, dict):
                        _collect(alt.get("page_match"))
        return out

    def _cleanup_match_thumb(self, safe_name: str) -> None:
        if not safe_name or not safe_name.startswith("match_"):
            return
        with self._lock:
            ref_hit = self._conn.execute(
                "SELECT 1 FROM history WHERE payload_json LIKE ? LIMIT 1;",
                (f"%{safe_name}%",),
            ).fetchone()
        if ref_hit:
            return
        target = self._thumbs_dir / safe_name
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass

    def _cleanup_query_thumb(self, thumb_name: str | None) -> None:
        if not thumb_name:
            return
        safe_name = Path(thumb_name).name
        if safe_name != thumb_name or not safe_name.startswith("query_"):
            return
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM history WHERE thumb_path = ? LIMIT 1;",
                (safe_name,),
            ).fetchone()
        if row:
            return
        target = self._thumbs_dir / safe_name
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass

    def list_favorites(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT album_id, title, author, category, tags_json,
                       cover_local, note, created_at
                FROM favorites
                ORDER BY created_at DESC;
                """
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                tags = json.loads(row["tags_json"])
            except Exception:
                tags = []
            results.append(
                {
                    "album_id": row["album_id"],
                    "title": row["title"],
                    "author": row["author"] or "",
                    "category": row["category"] or "",
                    "tags": tags if isinstance(tags, list) else [],
                    "cover_local": row["cover_local"] or "",
                    "note": row["note"] or "",
                    "created_at": row["created_at"],
                }
            )
        return results

    def upsert_favorite(
        self,
        album_id: str,
        title: str,
        author: str = "",
        category: str = "",
        tags: list[str] | None = None,
        cover_local: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        album_id = str(album_id).strip()
        ts = utc_now_iso()
        tags_list = [str(t) for t in (tags or []) if str(t).strip()]
        tags_json = json.dumps(tags_list, ensure_ascii=False)
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_at FROM favorites WHERE album_id = ?;",
                (album_id,),
            ).fetchone()
            if existing:
                ts = existing["created_at"]
            self._conn.execute(
                """
                INSERT OR REPLACE INTO favorites (
                    album_id, title, author, category, tags_json,
                    cover_local, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (album_id, title, author, category, tags_json, cover_local, note, ts),
            )
            self._conn.commit()
        return {
            "album_id": album_id,
            "title": title,
            "author": author,
            "category": category,
            "tags": tags_list,
            "cover_local": cover_local,
            "note": note,
            "created_at": ts,
        }

    def delete_favorite(self, album_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM favorites WHERE album_id = ?;",
                (str(album_id).strip(),),
            )
            self._conn.commit()
            return (cur.rowcount or 0) > 0

    def is_favorite(self, album_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM favorites WHERE album_id = ? LIMIT 1;",
                (str(album_id).strip(),),
            ).fetchone()
            return row is not None

    def favorite_ids(self) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT album_id FROM favorites;").fetchall()
            return {str(row["album_id"]) for row in rows}
