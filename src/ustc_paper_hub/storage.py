"""SQLite + FTS5 local storage for user library, search cache, collections, annotations, and notes."""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .models import Annotation, AnnotationCreate, AnnotationUpdate, Collection, LibraryStats, Paper, PaperUpdateRequest


def sanitize_fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", raw)
    if not tokens:
        return ""
    return " ".join(f'"{t}"' for t in tokens)


class LibraryStorage:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS collections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS papers (
                    paper_id TEXT PRIMARY KEY,
                    doi TEXT,
                    arxiv_id TEXT,
                    title TEXT NOT NULL,
                    authors_json TEXT NOT NULL,
                    year INTEGER,
                    venue TEXT,
                    publisher TEXT DEFAULT 'Other',
                    abstract TEXT,
                    cited_by_count INTEGER DEFAULT 0,
                    oa_pdf_url TEXT,
                    source TEXT NOT NULL,
                    local_pdf_path TEXT,
                    local_md_path TEXT,
                    sha256 TEXT,
                    reading_status TEXT DEFAULT 'unread',
                    starred INTEGER DEFAULT 0,
                    tags_json TEXT DEFAULT '[]',
                    collection_id INTEGER,
                    note_path TEXT,
                    note_content TEXT DEFAULT '',
                    in_library INTEGER DEFAULT 0,
                    last_page INTEGER DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);

                CREATE TABLE IF NOT EXISTS annotations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    paper_id TEXT NOT NULL,
                    page_num INTEGER NOT NULL DEFAULT 1,
                    kind TEXT NOT NULL DEFAULT 'highlight',
                    color TEXT NOT NULL DEFAULT 'yellow',
                    x REAL,
                    y REAL,
                    w REAL,
                    h REAL,
                    quote_text TEXT NOT NULL DEFAULT '',
                    comment TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_annotations_paper ON annotations(paper_id);

                CREATE TABLE IF NOT EXISTS download_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    paper_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
                    paper_id UNINDEXED,
                    title,
                    abstract,
                    fulltext
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(papers)").fetchall()}
            migrations = (
                ("publisher", "TEXT DEFAULT 'Other'"),
                ("reading_status", "TEXT DEFAULT 'unread'"),
                ("starred", "INTEGER DEFAULT 0"),
                ("tags_json", "TEXT DEFAULT '[]'"),
                ("collection_id", "INTEGER"),
                ("note_path", "TEXT"),
                ("note_content", "TEXT DEFAULT ''"),
                ("in_library", "INTEGER DEFAULT 0"),
                ("last_page", "INTEGER DEFAULT 1"),
            )
            for col_name, col_def in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE papers ADD COLUMN {col_name} {col_def}")
            ann_cols = {r["name"] for r in conn.execute("PRAGMA table_info(annotations)").fetchall()}
            for col_name, col_def in (
                ("kind", "TEXT NOT NULL DEFAULT 'highlight'"),
                ("x", "REAL"),
                ("y", "REAL"),
                ("w", "REAL"),
                ("h", "REAL"),
            ):
                if col_name not in ann_cols:
                    conn.execute(f"ALTER TABLE annotations ADD COLUMN {col_name} {col_def}")
            # Promote already-downloaded or collected papers in legacy DBs to in_library=1
            conn.execute(
                """
                UPDATE papers SET in_library = 1
                WHERE in_library = 0 AND (
                    local_pdf_path IS NOT NULL
                    OR starred = 1
                    OR collection_id IS NOT NULL
                    OR COALESCE(note_content, '') != ''
                )
                """
            )

    def _row_to_paper(self, row: sqlite3.Row) -> Paper:
        keys = set(row.keys())
        status = row["reading_status"] if "reading_status" in keys and row["reading_status"] in ("unread", "reading", "read", "cited") else "unread"
        return Paper(
            paper_id=row["paper_id"],
            doi=row["doi"],
            arxiv_id=row["arxiv_id"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            year=row["year"],
            venue=row["venue"],
            publisher=row["publisher"] if "publisher" in keys and row["publisher"] else "Other",
            abstract=row["abstract"],
            cited_by_count=row["cited_by_count"] or 0,
            oa_pdf_url=row["oa_pdf_url"],
            source=row["source"],
            local_pdf_path=row["local_pdf_path"],
            local_md_path=row["local_md_path"],
            sha256=row["sha256"],
            reading_status=status,  # type: ignore[arg-type]
            starred=bool(row["starred"]) if "starred" in keys else False,
            tags=json.loads(row["tags_json"] or "[]") if "tags_json" in keys else [],
            collection_id=row["collection_id"] if "collection_id" in keys else None,
            note_path=row["note_path"] if "note_path" in keys else None,
            in_library=bool(row["in_library"]) if "in_library" in keys else False,
            last_page=int(row["last_page"]) if "last_page" in keys and row["last_page"] else 1,
        )

    # --- Collections ---
    def list_collections(self) -> list[Collection]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.name, c.created_at, COUNT(p.paper_id) AS paper_count
                FROM collections c
                LEFT JOIN papers p ON p.collection_id = c.id AND p.in_library = 1
                GROUP BY c.id
                ORDER BY c.name COLLATE NOCASE ASC
                """
            ).fetchall()
            return [
                Collection(id=int(r["id"]), name=r["name"], paper_count=int(r["paper_count"]), created_at=r["created_at"])
                for r in rows
            ]

    def create_collection(self, name: str) -> Collection:
        clean = name.strip()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("INSERT OR IGNORE INTO collections (name, created_at) VALUES (?, ?)", (clean, now))
            row = conn.execute("SELECT id, name, created_at FROM collections WHERE name = ?", (clean,)).fetchone()
            return Collection(id=int(row["id"]), name=row["name"], paper_count=0, created_at=row["created_at"])

    def delete_collection(self, collection_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE papers SET collection_id = NULL WHERE collection_id = ?", (collection_id,))
            conn.execute("DELETE FROM collections WHERE id = ?", (collection_id,))

    # --- Annotations (Spatial PDF boxes, pins, highlights & comments) ---
    def _row_to_ann(self, r: sqlite3.Row) -> Annotation:
        keys = set(r.keys())
        kind = r["kind"] if "kind" in keys and r["kind"] in ("highlight", "box", "pin") else "highlight"
        return Annotation(
            id=int(r["id"]),
            paper_id=r["paper_id"],
            page_num=int(r["page_num"]),
            kind=kind,  # type: ignore[arg-type]
            color=r["color"],  # type: ignore[arg-type]
            x=r["x"] if "x" in keys else None,
            y=r["y"] if "y" in keys else None,
            w=r["w"] if "w" in keys else None,
            h=r["h"] if "h" in keys else None,
            quote_text=r["quote_text"] or "",
            comment=r["comment"] or "",
            created_at=r["created_at"],
        )

    def list_annotations(self, paper_id: str) -> list[Annotation]:
        existing = self.get_paper(paper_id)
        pid = existing.paper_id if existing else paper_id
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM annotations WHERE paper_id = ? ORDER BY page_num ASC, id ASC",
                (pid,),
            ).fetchall()
            return [self._row_to_ann(r) for r in rows]

    def create_annotation(self, paper_id: str, req: AnnotationCreate) -> Optional[Annotation]:
        existing = self.get_paper(paper_id)
        if not existing:
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO annotations (paper_id, page_num, kind, color, x, y, w, h, quote_text, comment, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    existing.paper_id,
                    req.page_num,
                    req.kind,
                    req.color,
                    req.x,
                    req.y,
                    req.w,
                    req.h,
                    req.quote_text.strip(),
                    req.comment.strip(),
                    now,
                ),
            )
            conn.execute("UPDATE papers SET in_library = 1, updated_at = ? WHERE paper_id = ?", (now, existing.paper_id))
            ann_id = int(cur.lastrowid)
        return Annotation(
            id=ann_id,
            paper_id=existing.paper_id,
            page_num=req.page_num,
            kind=req.kind,
            color=req.color,
            x=req.x,
            y=req.y,
            w=req.w,
            h=req.h,
            quote_text=req.quote_text.strip(),
            comment=req.comment.strip(),
            created_at=now,
        )

    def update_annotation(self, ann_id: int, req: AnnotationUpdate) -> Optional[Annotation]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM annotations WHERE id = ?", (ann_id,)).fetchone()
            if not row:
                return None
            color = req.color if req.color is not None else row["color"]
            quote_text = req.quote_text if req.quote_text is not None else row["quote_text"]
            comment = req.comment if req.comment is not None else row["comment"]
            x = req.x if req.x is not None else row["x"]
            y = req.y if req.y is not None else row["y"]
            w = req.w if req.w is not None else row["w"]
            h = req.h if req.h is not None else row["h"]
            conn.execute(
                "UPDATE annotations SET color = ?, quote_text = ?, comment = ?, x = ?, y = ?, w = ?, h = ? WHERE id = ?",
                (color, quote_text, comment, x, y, w, h, ann_id),
            )
            updated_row = conn.execute("SELECT * FROM annotations WHERE id = ?", (ann_id,)).fetchone()
            return self._row_to_ann(updated_row)

    def delete_annotation(self, ann_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM annotations WHERE id = ?", (ann_id,))
            return cur.rowcount > 0

    # --- Papers ---
    def upsert_paper(self, paper: Paper, fulltext: str = "", in_library: Optional[bool] = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT local_pdf_path, local_md_path, sha256, reading_status, starred, tags_json, collection_id, note_path, note_content, in_library FROM papers WHERE paper_id = ?",
                (paper.paper_id,),
            ).fetchone()
            local_pdf = paper.local_pdf_path or (existing["local_pdf_path"] if existing else None)
            local_md = paper.local_md_path or (existing["local_md_path"] if existing else None)
            sha256 = paper.sha256 or (existing["sha256"] if existing else None)
            reading_status = existing["reading_status"] if existing and paper.reading_status == "unread" else paper.reading_status
            starred = int(existing["starred"]) if existing and not paper.starred else int(paper.starred)
            tags_json = existing["tags_json"] if existing and not paper.tags else json.dumps(paper.tags, ensure_ascii=False)
            collection_id = paper.collection_id if paper.collection_id is not None else (existing["collection_id"] if existing else None)
            note_path = paper.note_path or (existing["note_path"] if existing else None)
            note_content = existing["note_content"] if existing else ""

            auto_in_lib = bool(local_pdf or starred or collection_id is not None or paper.in_library)
            prev_in_lib = bool(existing["in_library"]) if existing else False
            final_in_lib = int(in_library if in_library is not None else (prev_in_lib or True))

            conn.execute(
                """
                INSERT INTO papers (
                    paper_id, doi, arxiv_id, title, authors_json, year, venue, publisher, abstract,
                    cited_by_count, oa_pdf_url, source, local_pdf_path, local_md_path, sha256,
                    reading_status, starred, tags_json, collection_id, note_path, note_content, in_library, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    doi = COALESCE(excluded.doi, papers.doi),
                    arxiv_id = COALESCE(excluded.arxiv_id, papers.arxiv_id),
                    title = excluded.title,
                    authors_json = excluded.authors_json,
                    year = COALESCE(excluded.year, papers.year),
                    venue = COALESCE(excluded.venue, papers.venue),
                    publisher = COALESCE(excluded.publisher, papers.publisher),
                    abstract = COALESCE(excluded.abstract, papers.abstract),
                    cited_by_count = MAX(excluded.cited_by_count, papers.cited_by_count),
                    oa_pdf_url = COALESCE(excluded.oa_pdf_url, papers.oa_pdf_url),
                    local_pdf_path = COALESCE(excluded.local_pdf_path, papers.local_pdf_path),
                    local_md_path = COALESCE(excluded.local_md_path, papers.local_md_path),
                    sha256 = COALESCE(excluded.sha256, papers.sha256),
                    in_library = MAX(excluded.in_library, papers.in_library),
                    updated_at = excluded.updated_at
                """,
                (
                    paper.paper_id,
                    paper.doi,
                    paper.arxiv_id,
                    paper.title,
                    json.dumps(paper.authors, ensure_ascii=False),
                    paper.year,
                    paper.venue,
                    paper.publisher,
                    paper.abstract,
                    paper.cited_by_count,
                    paper.oa_pdf_url,
                    paper.source,
                    local_pdf,
                    local_md,
                    sha256,
                    reading_status,
                    starred,
                    tags_json,
                    collection_id,
                    note_path,
                    note_content,
                    final_in_lib,
                    now,
                ),
            )
            self._reindex_fts(conn, paper.paper_id, paper.title, paper.abstract or "", f"{fulltext}\n{note_content}")

    def _reindex_fts(self, conn: sqlite3.Connection, paper_id: str, title: str, abstract: str, fulltext: str) -> None:
        conn.execute("DELETE FROM papers_fts WHERE paper_id = ?", (paper_id,))
        conn.execute(
            "INSERT INTO papers_fts (paper_id, title, abstract, fulltext) VALUES (?, ?, ?, ?)",
            (paper_id, title, abstract, fulltext),
        )

    def update_paper_meta(self, paper_id: str, req: PaperUpdateRequest) -> Optional[Paper]:
        existing = self.get_paper(paper_id)
        if not existing:
            return None
        now = datetime.now(timezone.utc).isoformat()
        title = req.title if req.title is not None else existing.title
        authors = req.authors if req.authors is not None else existing.authors
        year = req.year if req.year is not None else existing.year
        venue = req.venue if req.venue is not None else existing.venue
        publisher = req.publisher if req.publisher is not None else existing.publisher
        status = req.reading_status if req.reading_status is not None else existing.reading_status
        starred = req.starred if req.starred is not None else existing.starred
        tags = [t.strip() for t in req.tags if t.strip()] if req.tags is not None else existing.tags
        collection_id = None if req.clear_collection else (
            req.collection_id if req.collection_id is not None else existing.collection_id
        )
        in_lib = req.in_library if req.in_library is not None else True
        last_page = req.last_page if req.last_page is not None else existing.last_page

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE papers SET
                    title = ?, authors_json = ?, year = ?, venue = ?, publisher = ?,
                    reading_status = ?, starred = ?, tags_json = ?, collection_id = ?,
                    in_library = ?, last_page = ?, updated_at = ?
                WHERE paper_id = ?
                """,
                (
                    title,
                    json.dumps(authors, ensure_ascii=False),
                    year,
                    venue,
                    publisher,
                    status,
                    int(starred),
                    json.dumps(tags, ensure_ascii=False),
                    collection_id,
                    int(in_lib),
                    last_page,
                    now,
                    existing.paper_id,
                ),
            )
        return self.get_paper(existing.paper_id)

    def delete_paper(self, paper_id: str) -> bool:
        existing = self.get_paper(paper_id)
        if not existing:
            return False
        with self._connect() as conn:
            conn.execute("DELETE FROM annotations WHERE paper_id = ?", (existing.paper_id,))
            conn.execute("DELETE FROM papers WHERE paper_id = ?", (existing.paper_id,))
            conn.execute("DELETE FROM papers_fts WHERE paper_id = ?", (existing.paper_id,))
        return True

    def get_note(self, paper_id: str) -> Optional[tuple[str, Optional[str]]]:
        existing = self.get_paper(paper_id)
        if not existing:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT note_content, note_path FROM papers WHERE paper_id = ?",
                (existing.paper_id,),
            ).fetchone()
            content = row["note_content"] or ""
            note_path = row["note_path"]
            if note_path and Path(note_path).exists() and not content:
                content = Path(note_path).read_text(encoding="utf-8")
            return content, note_path

    def save_note(self, paper_id: str, content: str, notes_dir: Path, append: bool = False) -> Optional[tuple[str, str]]:
        existing = self.get_paper(paper_id)
        if not existing:
            return None
        notes_dir.mkdir(parents=True, exist_ok=True)
        prev_content, prev_path = self.get_note(existing.paper_id) or ("", None)
        final_content = f"{prev_content.rstrip()}\n\n{content.strip()}\n" if (append and prev_content.strip()) else content
        safe_stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", existing.paper_id)[:80]
        target = Path(prev_path) if prev_path else (notes_dir / f"{safe_stem}.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(final_content, encoding="utf-8")

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE papers SET note_content = ?, note_path = ?, in_library = 1, updated_at = ? WHERE paper_id = ?",
                (final_content, str(target), now, existing.paper_id),
            )
            self._reindex_fts(conn, existing.paper_id, existing.title, existing.abstract or "", final_content)
        return final_content, str(target)

    def get_paper(self, paper_id_or_doi: str) -> Optional[Paper]:
        norm = paper_id_or_doi.strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM papers WHERE paper_id = ? OR LOWER(doi) = LOWER(?)",
                (norm, norm.removeprefix("https://doi.org/")),
            ).fetchone()
            return self._row_to_paper(row) if row else None

    def list_papers(
        self,
        limit: int = 100,
        offset: int = 0,
        collection_id: Optional[int] = None,
        reading_status: Optional[str] = None,
        starred: Optional[bool] = None,
        tag: Optional[str] = None,
        downloaded_only: bool = False,
        library_only: bool = True,
    ) -> list[Paper]:
        clauses: list[str] = []
        params: list[object] = []
        if library_only:
            clauses.append("in_library = 1")
        if downloaded_only:
            clauses.append("local_pdf_path IS NOT NULL")
        if collection_id is not None:
            clauses.append("collection_id = ?")
            params.append(collection_id)
        if reading_status:
            clauses.append("reading_status = ?")
            params.append(reading_status)
        if starred is not None:
            clauses.append("starred = ?")
            params.append(int(starred))
        if tag:
            clauses.append("tags_json LIKE ?")
            params.append(f'%"{tag.strip()}"%')

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM papers {where} ORDER BY starred DESC, updated_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            return [self._row_to_paper(r) for r in rows]

    def search_local(self, query: str, limit: int = 30, library_only: bool = True) -> list[Paper]:
        safe_q = sanitize_fts_query(query)
        lib_filter = "AND p.in_library = 1" if library_only else ""
        lib_filter_plain = "AND in_library = 1" if library_only else ""
        with self._connect() as conn:
            if safe_q:
                try:
                    rows = conn.execute(
                        f"""
                        SELECT p.* FROM papers p
                        JOIN papers_fts f ON p.paper_id = f.paper_id
                        WHERE papers_fts MATCH ? {lib_filter}
                        ORDER BY bm25(papers_fts)
                        LIMIT ?
                        """,
                        (safe_q, limit),
                    ).fetchall()
                    if rows:
                        return [self._row_to_paper(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            like = f"%{query.strip()}%"
            rows = conn.execute(
                f"""
                SELECT * FROM papers
                WHERE (title LIKE ? OR COALESCE(abstract, '') LIKE ? OR COALESCE(doi, '') LIKE ? OR COALESCE(note_content, '') LIKE ?)
                {lib_filter_plain}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, like, like, limit),
            ).fetchall()
            return [self._row_to_paper(r) for r in rows]

    def log_download(self, paper_id: str, channel: str, status: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO download_logs (paper_id, channel, status, created_at) VALUES (?, ?, ?, ?)",
                (paper_id, channel, status, now),
            )

    def count_today_downloads(self) -> int:
        today_prefix = datetime.now(timezone.utc).date().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM download_logs
                WHERE created_at LIKE ? AND status IN ('downloaded_oa', 'downloaded_ustc_bridge')
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_stats(self, daily_limit: int) -> LibraryStats:
        with self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM papers WHERE in_library = 1").fetchone()[0]
            pdfs = conn.execute("SELECT COUNT(*) FROM papers WHERE in_library = 1 AND local_pdf_path IS NOT NULL").fetchone()[0]
            mds = conn.execute("SELECT COUNT(*) FROM papers WHERE in_library = 1 AND local_md_path IS NOT NULL").fetchone()[0]
        return LibraryStats(
            total_papers=int(total),
            downloaded_pdfs=int(pdfs),
            parsed_markdowns=int(mds),
            today_downloads=self.count_today_downloads(),
            daily_limit=daily_limit,
        )
