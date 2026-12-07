"""MCP Server exposing closed-loop search, download, reading, collections, and notes to AI agents."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

try:
    from mcp.server.fastmcp import FastMCP as _MCPServer
except ImportError:
    from mcp.server.mcpserver import MCPServer as _MCPServer  # type: ignore[import-not-found]

from .config import Settings
from .downloader import DownloadManager
from .models import DownloadRequest, PaperUpdateRequest, SearchRequest
from .parser import paper_to_bibtex, read_markdown_pages
from .search import AggregatedSearcher
from .storage import LibraryStorage

settings = Settings().load_persisted()
settings.ensure_dirs()
storage = LibraryStorage(settings.db_path)
searcher = AggregatedSearcher(mailto=settings.unpaywall_email)
downloader = DownloadManager(settings, storage)

mcp = _MCPServer("ustc-paper-hub")


@mcp.tool()
async def search_papers(
    query: str,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort_by: str = "relevance",
    oa_only: bool = False,
    publisher: Optional[str] = None,
    limit: int = 15,
) -> dict:
    """Aggregate English academic search across OpenAlex, Semantic Scholar, CrossRef, and arXiv with publisher source tags."""
    valid_sort = sort_by if sort_by in ("relevance", "citations", "year") else "relevance"
    req = SearchRequest(
        query=query,
        year_from=year_from,
        year_to=year_to,
        sort_by=valid_sort,  # type: ignore[arg-type]
        oa_only=oa_only,
        publisher=publisher,
        limit=min(limit, 30),
    )
    res = await searcher.search(req)
    for p in res.papers:
        storage.upsert_paper(p)
    return res.model_dump()


@mcp.tool()
def search_local_library(query: str, limit: int = 15) -> list[dict]:
    """Full-text search across locally cached titles, abstracts, parsed PDFs, and personal reading notes."""
    return [p.model_dump() for p in storage.search_local(query, limit=limit)]


@mcp.tool()
def list_collections() -> list[dict]:
    """List all user research collections/folders and their paper counts."""
    return [c.model_dump() for c in storage.list_collections()]


@mcp.tool()
def update_paper_meta(
    paper_id: str,
    reading_status: Optional[str] = None,
    starred: Optional[bool] = None,
    tags: Optional[list[str]] = None,
    collection_id: Optional[int] = None,
) -> dict:
    """Update a paper's reading status (unread/reading/read/cited), star, tags, or collection."""
    valid_status = reading_status if reading_status in ("unread", "reading", "read", "cited") else None
    updated = storage.update_paper_meta(
        paper_id,
        PaperUpdateRequest(
            reading_status=valid_status,  # type: ignore[arg-type]
            starred=starred,
            tags=tags,
            collection_id=collection_id,
        ),
    )
    if not updated:
        return {"error": f"未找到论文 {paper_id}"}
    return updated.model_dump()


@mcp.tool()
def get_paper_note(paper_id: str) -> str:
    """Read the user's Markdown reading notes for a paper."""
    res = storage.get_note(paper_id)
    if res is None:
        return f"未找到论文 {paper_id}。"
    return res[0] or "该论文暂无笔记。"


@mcp.tool()
def save_paper_note(paper_id: str, content: str, append: bool = True) -> dict:
    """Write or append Markdown reading notes for a paper (synced to local notes/*.md)."""
    res = storage.save_note(paper_id, content, settings.notes_dir, append=append)
    if res is None:
        return {"error": f"未找到论文 {paper_id}"}
    return {"status": "saved", "note_path": res[1]}


@mcp.tool()
async def download_papers(
    paper_ids: list[str],
    allow_ustc_bridge: bool = False,
    confirm_batch: bool = False,
) -> dict:
    """Download paper PDFs (OA first, optional local USTC Shibboleth bridge fallback)."""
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
def export_bibtex(paper_id: Optional[str] = None, collection_id: Optional[int] = None) -> str:
    """Export BibTeX for a single paper or an entire research collection."""
    if paper_id:
        paper = storage.get_paper(paper_id)
        if not paper:
            return f"未找到论文 {paper_id}。"
        return paper_to_bibtex(paper)
    papers = storage.list_papers(limit=500, collection_id=collection_id)
    return "\n".join(paper_to_bibtex(p) for p in papers)


@mcp.tool()
def get_library_stats() -> dict:
    """Return local library counts and remaining daily download quota."""
    return storage.get_stats(daily_limit=settings.daily_download_limit).model_dump()


def run_mcp_stdio() -> None:
    try:
        mcp.run(transport="stdio")
    except TypeError:
        mcp.run()


if __name__ == "__main__":
    run_mcp_stdio()


@mcp.tool()
def get_paper_annotations(paper_id: str) -> list[dict]:
    """Read all PDF highlights and user comments saved in the full-screen reader for a paper."""
    return [a.model_dump() for a in storage.list_annotations(paper_id)]


@mcp.tool()
def create_collection(name: str) -> dict:
    """Create a new research collection/folder in the user's library."""
    return storage.create_collection(name).model_dump()


@mcp.tool()
def add_paper_annotation(
    paper_id: str,
    page_num: int,
    quote_text: str = "",
    comment: str = "",
    color: str = "yellow",
    kind: str = "highlight",
    x: Optional[float] = None,
    y: Optional[float] = None,
    w: Optional[float] = None,
    h: Optional[float] = None,
) -> dict:
    """
    Add a PDF annotation (highlight, spatial box, or sticky pin) directly onto any page and position.
    Coordinates x, y, w, h are normalized ratios in [0.0, 1.0].
    """
    from .models import AnnotationCreate
    from .parser import locate_text_bbox_in_pdf

    valid_color = color if color in ("yellow", "green", "blue", "pink") else "yellow"
    valid_kind = kind if kind in ("highlight", "box", "pin") else "highlight"
    paper = storage.get_paper(paper_id)
    if (x is None or y is None) and paper and paper.local_pdf_path and Path(paper.local_pdf_path).exists() and quote_text.strip():
        bbox = locate_text_bbox_in_pdf(Path(paper.local_pdf_path), max(1, page_num), quote_text)
        if bbox:
            x, y, w, h = bbox
            valid_kind = "box"
    if x is None or y is None:
        existing_on_page = [a for a in storage.list_annotations(paper_id) if a.page_num == max(1, page_num)]
        x = 0.92
        y = round(min(0.88, 0.14 + len(existing_on_page) * 0.09), 4)
        valid_kind = "pin"

    ann = storage.create_annotation(
        paper_id,
        AnnotationCreate(
            page_num=max(1, page_num),
            kind=valid_kind,  # type: ignore[arg-type]
            color=valid_color,  # type: ignore[arg-type]
            x=x,
            y=y,
            w=w,
            h=h,
            quote_text=quote_text,
            comment=comment,
        ),
    )
    if not ann:
        return {"error": f"未找到论文 {paper_id}"}
    return ann.model_dump()


@mcp.tool()
def update_paper_annotation(
    annotation_id: int,
    comment: Optional[str] = None,
    quote_text: Optional[str] = None,
    color: Optional[str] = None,
    x: Optional[float] = None,
    y: Optional[float] = None,
    w: Optional[float] = None,
    h: Optional[float] = None,
) -> dict:
    """Edit an existing PDF annotation's comment, quote text, color, or normalized position."""
    from .models import AnnotationUpdate

    valid_color = color if color in ("yellow", "green", "blue", "pink") else None
    updated = storage.update_annotation(
        annotation_id,
        AnnotationUpdate(
            color=valid_color,  # type: ignore[arg-type]
            quote_text=quote_text,
            comment=comment,
            x=x,
            y=y,
            w=w,
            h=h,
        ),
    )
    if not updated:
        return {"error": f"未找到批注 {annotation_id}"}
    return updated.model_dump()


@mcp.tool()
def delete_paper_annotation(annotation_id: int) -> dict:
    """Delete a PDF annotation by its ID."""
    ok = storage.delete_annotation(annotation_id)
    return {"status": "deleted" if ok else "not_found", "annotation_id": annotation_id}


@mcp.tool()
async def translate_academic_text(text: str, target_lang: str = "中文") -> dict:
    """Translate academic text using the configured LLM or free fallback translator."""
    from .ai_service import translate_text

    translated, engine = await translate_text(text, settings, target_lang=target_lang)
    return {"translated": translated, "engine": engine}


@mcp.tool()
def annotate_pdf_by_quote(
    paper_id: str,
    page_num: int,
    quote_text: str,
    comment: str,
    color: str = "yellow",
) -> dict:
    """
    Locate an exact sentence/formula quote on a PDF page automatically and draw a colored highlight box
    with your comment directly onto the PDF (visible live in the user's PDF reader and exported PDFs).
    """
    from .models import AnnotationCreate
    from .parser import locate_text_bbox_in_pdf

    paper = storage.get_paper(paper_id)
    if not paper:
        return {"error": f"未找到论文 {paper_id}"}
    valid_color = color if color in ("yellow", "green", "blue", "pink") else "yellow"
    bbox = None
    if paper.local_pdf_path and Path(paper.local_pdf_path).exists():
        bbox = locate_text_bbox_in_pdf(Path(paper.local_pdf_path), page_num, quote_text)

    if bbox:
        x, y, w, h = bbox
        kind = "box"
    else:
        x, y, w, h = 0.92, 0.2, None, None
        kind = "pin"

    ann = storage.create_annotation(
        paper.paper_id,
        AnnotationCreate(
            page_num=max(1, page_num),
            kind=kind,  # type: ignore[arg-type]
            color=valid_color,  # type: ignore[arg-type]
            x=x,
            y=y,
            w=w,
            h=h,
            quote_text=quote_text,
            comment=comment,
        ),
    )
    if not ann:
        return {"error": "创建批注失败"}
    return {
        "status": "annotated",
        "matched_exact_bbox": bbox is not None,
        "annotation": ann.model_dump(),
    }


@mcp.tool()
def sync_annotations_to_pdf(paper_id: str) -> dict:
    """Burn all saved highlights and AI comments into a standard *_annotated.pdf file in the user's PDF folder."""
    from .parser import export_annotated_pdf

    paper = storage.get_paper(paper_id)
    if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
        return {"error": f"未找到论文 {paper_id} 的本地 PDF 文件。"}
    src = Path(paper.local_pdf_path)
    anns = storage.list_annotations(paper.paper_id)
    out_bytes = export_annotated_pdf(src, anns)
    out_path = src.with_name(f"{src.stem}_annotated.pdf")
    out_path.write_bytes(out_bytes)
    return {"status": "saved", "annotated_pdf_path": str(out_path), "annotation_count": len(anns)}


@mcp.tool()
async def get_paper_citations(paper_id: str, direction: str = "references", limit: int = 15) -> dict:
    """Snowball upstream references ('references') or downstream citing works ('cited_by') via OpenAlex."""
    import httpx

    paper = storage.get_paper(paper_id)
    if not paper or not paper.doi:
        return {"error": f"论文 {paper_id} 缺少 DOI，无法查引文。"}
    valid_dir = "cited_by" if direction == "cited_by" else "references"
    async with httpx.AsyncClient(
        headers={"User-Agent": "ustc-paper-hub/4.0.0 (local-academic-assistant)"},
        follow_redirects=True,
    ) as client:
        items = await searcher.openalex.get_citations(paper.doi, direction=valid_dir, client=client, limit=min(limit, 30))
    for p in items:
        storage.upsert_paper(p, in_library=False)
    return {"source_title": paper.title, "direction": valid_dir, "papers": [p.model_dump() for p in items]}
