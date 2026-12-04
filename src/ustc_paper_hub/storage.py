"""SQLite + FTS5 local storage for papers and download audit logs."""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .models import LibraryStats, Paper


def sanitize_fts_query(raw: str) -> str:
    """Convert arbitrary user input (including DOIs, hyphens, C++) into a safe FTS5 MATCH string."""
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
                CREATE TABLE IF NOT EXISTS papers (
                    paper_id TEXT PRIMARY KEY,
                    doi TEXT,
                    arxiv_id TEXT,
                    title TEXT NOT NULL,
                    authors_json TEXT NOT NULL,
                    year INTEGER,
                    venue TEXT,
                    abstract TEXT,
                    cited_by_count INTEGER DEFAULT 0,
                    oa_pdf_url TEXT,
                    source TEXT NOT NULL,
                    local_pdf_path TEXT,
                    local_md_path TEXT,
                    sha256 TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);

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

    def _row_to_paper(self, row: sqlite3.Row) -> Paper:
        return Paper(
            paper_id=row["paper_id"],
            doi=row["doi"],
            arxiv_id=row["arxiv_id"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            year=row["year"],
            venue=row["venue"],
            abstract=row["abstract"],
            cited_by_count=row["cited_by_count"] or 0,
            oa_pdf_url=row["oa_pdf_url"],
            source=row["source"],
            local_pdf_path=row["local_pdf_path"],
            local_md_path=row["local_md_path"],
            sha256=row["sha256"],
        )

    def upsert_paper(self, paper: Paper, fulltext: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT local_pdf_path, local_md_path, sha256 FROM papers WHERE paper_id = ?",
                (paper.paper_id,),
            ).fetchone()
            local_pdf = paper.local_pdf_path or (existing["local_pdf_path"] if existing else None)
            local_md = paper.local_md_path or (existing["local_md_path"] if existing else None)
            sha256 = paper.sha256 or (existing["sha256"] if existing else None)

            conn.execute(
                """
                INSERT INTO papers (
                    paper_id, doi, arxiv_id, title, authors_json, year, venue, abstract,
                    cited_by_count, oa_pdf_url, source, local_pdf_path, local_md_path, sha256, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    doi = COALESCE(excluded.doi, papers.doi),
                    arxiv_id = COALESCE(excluded.arxiv_id, papers.arxiv_id),
                    title = excluded.title,
                    authors_json = excluded.authors_json,
                    year = COALESCE(excluded.year, papers.year),
                    venue = COALESCE(excluded.venue, papers.venue),
                    abstract = COALESCE(excluded.abstract, papers.abstract),
                    cited_by_count = MAX(excluded.cited_by_count, papers.cited_by_count),
                    oa_pdf_url = COALESCE(excluded.oa_pdf_url, papers.oa_pdf_url),
                    local_pdf_path = COALESCE(excluded.local_pdf_path, papers.local_pdf_path),
                    local_md_path = COALESCE(excluded.local_md_path, papers.local_md_path),
                    sha256 = COALESCE(excluded.sha256, papers.sha256),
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
                    paper.abstract,
                    paper.cited_by_count,
                    paper.oa_pdf_url,
                    paper.source,
                    local_pdf,
                    local_md,
                    sha256,
                    now,
                ),
            )
            conn.execute("DELETE FROM papers_fts WHERE paper_id = ?", (paper.paper_id,))
            conn.execute(
                "INSERT INTO papers_fts (paper_id, title, abstract, fulltext) VALUES (?, ?, ?, ?)",
                (paper.paper_id, paper.title, paper.abstract or "", fulltext),
            )

    def get_paper(self, paper_id_or_doi: str) -> Optional[Paper]:
        norm = paper_id_or_doi.strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM papers WHERE paper_id = ? OR LOWER(doi) = LOWER(?)",
                (norm, norm.removeprefix("https://doi.org/")),
            ).fetchone()
            return self._row_to_paper(row) if row else None

    def list_papers(self, limit: int = 20, offset: int = 0) -> list[Paper]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM papers ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            return [self._row_to_paper(r) for r in rows]

    def search_local(self, query: str, limit: int = 10) -> list[Paper]:
        safe_q = sanitize_fts_query(query)
        with self._connect() as conn:
            if safe_q:
                try:
                    rows = conn.execute(
                        """
                        SELECT p.* FROM papers p
                        JOIN papers_fts f ON p.paper_id = f.paper_id
                        WHERE papers_fts MATCH ?
                        ORDER BY bm25(papers_fts)
                        LIMIT ?
                        """,
                        (safe_q, limit),
                    ).fetchall()
                    if rows:
                        return [self._row_to_paper(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            # Safe LIKE fallback for substrings / DOIs / CJK partial matches
            like = f"%{query.strip()}%"
            rows = conn.execute(
                """
                SELECT * FROM papers
                WHERE title LIKE ? OR COALESCE(abstract, '') LIKE ? OR COALESCE(doi, '') LIKE ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, like, limit),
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
            total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
            pdfs = conn.execute("SELECT COUNT(*) FROM papers WHERE local_pdf_path IS NOT NULL").fetchone()[0]
            mds = conn.execute("SELECT COUNT(*) FROM papers WHERE local_md_path IS NOT NULL").fetchone()[0]
        return LibraryStats(
            total_papers=int(total),
            downloaded_pdfs=int(pdfs),
            parsed_markdowns=int(mds),
            today_downloads=self.count_today_downloads(),
            daily_limit=daily_limit,
        )
