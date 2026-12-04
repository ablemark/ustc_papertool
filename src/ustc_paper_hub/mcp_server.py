"""MCP Server exposing paper search, download, and reading tools to AI agents."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from mcp.server.fastmcp import FastMCP

from .config import Settings
from .downloader import DownloadManager
from .models import DownloadRequest, SearchRequest
from .parser import paper_to_bibtex, read_markdown_pages
from .search import AggregatedSearcher
from .storage import LibraryStorage

settings = Settings().load_persisted()
settings.ensure_dirs()
storage = LibraryStorage(settings.db_path)
searcher = AggregatedSearcher(mailto=settings.unpaywall_email)
downloader = DownloadManager(settings, storage)

mcp = FastMCP("ustc-paper-hub")


@mcp.tool()
async def search_papers(
    query: str,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    limit: int = 10,
) -> dict:
    """Aggregate academic paper search across OpenAlex and arXiv and cache results locally."""
    req = SearchRequest(query=query, year_from=year_from, year_to=year_to, limit=min(limit, 30))
    res = await searcher.search(req)
    for p in res.papers:
        storage.upsert_paper(p)
    return res.model_dump()


@mcp.tool()
def search_local_library(query: str, limit: int = 10) -> list[dict]:
    """Full-text search across locally cached paper titles, abstracts, and parsed PDFs."""
    return [p.model_dump() for p in storage.search_local(query, limit=limit)]


@mcp.tool()
async def download_papers(
    paper_ids: list[str],
    allow_ustc_bridge: bool = False,
    confirm_batch: bool = False,
) -> dict:
    """
    Download paper PDFs (OA first, optional local USTC Shibboleth bridge fallback).
    Enforces rate limiting, daily quota, and confirmation when requesting >3 papers.
    """
    req = DownloadRequest(
        paper_ids=paper_ids,
        allow_ustc_bridge=allow_ustc_bridge,
        confirm_batch=confirm_batch,
    )
    res = await downloader.download_batch(req)
    return res.model_dump()


@mcp.tool()
def read_paper_content(paper_id: str, start_page: int = 1, end_page: int = 3) -> str:
    """Read parsed Markdown pages of a downloaded paper to save context tokens."""
    paper = storage.get_paper(paper_id)
    if not paper:
        return f"未找到论文 {paper_id}。"
    if not paper.local_md_path or not Path(paper.local_md_path).exists():
        return f"论文 {paper.title} 尚未下载或未解析为 Markdown，请先调用 download_papers。"
    return read_markdown_pages(Path(paper.local_md_path), start_page=start_page, end_page=end_page)


@mcp.tool()
def export_bibtex(paper_id: str) -> str:
    """Export a clean BibTeX citation entry for a paper in the local library."""
    paper = storage.get_paper(paper_id)
    if not paper:
        return f"未找到论文 {paper_id}。"
    return paper_to_bibtex(paper)


@mcp.tool()
def get_library_stats() -> dict:
    """Return local library counts and remaining daily download quota."""
    return storage.get_stats(daily_limit=settings.daily_download_limit).model_dump()


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_stdio()
