"""Local PDF-to-Markdown extraction, offline PNG page rendering (pypdfium2), and BibTeX formatter."""

from __future__ import annotations

import io
import re
from pathlib import Path

from pypdf import PdfReader

from .models import Paper


def get_pdf_page_count(pdf_path: Path) -> int:
    reader = PdfReader(str(pdf_path))
    return len(reader.pages)


def get_pdf_page_text(pdf_path: Path, page_num: int) -> str:
    reader = PdfReader(str(pdf_path))
    idx = page_num - 1
    if idx < 0 or idx >= len(reader.pages):
        return ""
    raw = (reader.pages[idx].extract_text() or "").strip()
    return re.sub(r"\n{3,}", "\n\n", raw)


def render_pdf_page_png(pdf_path: Path, page_num: int, zoom: float = 1.8) -> bytes:
    """Render a 1-indexed PDF page to PNG bytes offline using pypdfium2 (no iframe/CDN needed)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        idx = page_num - 1
        if idx < 0 or idx >= len(doc):
            raise IndexError(f"Page {page_num} out of range (1..{len(doc)})")
        page = doc[idx]
        scale = max(0.8, min(3.0, zoom))
        bitmap = page.render(scale=scale)
        pil_image = bitmap.to_pil()
        buf = io.BytesIO()
        pil_image.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        doc.close()


def extract_pdf_to_markdown(pdf_path: Path, md_path: Path, max_pages: int | None = None) -> str:
    reader = PdfReader(str(pdf_path))
    pages = reader.pages[:max_pages] if max_pages else reader.pages

    chunks: list[str] = [f"# {pdf_path.stem}\n"]
    for idx, page in enumerate(pages, start=1):
        raw_text = (page.extract_text() or "").strip()
        cleaned = re.sub(r"\n{3,}", "\n\n", raw_text)
        chunks.append(f"\n## Page {idx}\n\n{cleaned}\n")

    markdown = "\n".join(chunks).strip() + "\n"
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(markdown, encoding="utf-8")
    return markdown


def read_markdown_pages(md_path: Path, start_page: int = 1, end_page: int = 3) -> str:
    content = md_path.read_text(encoding="utf-8")
    sections = re.split(r"(?=^## Page \d+$)", content, flags=re.MULTILINE)
    selected: list[str] = []
    for sec in sections:
        m = re.match(r"^## Page (\d+)", sec.strip())
        if not m:
            continue
        page_num = int(m.group(1))
        if start_page <= page_num <= end_page:
            selected.append(sec.strip())
    return "\n\n".join(selected) if selected else content[:6000]


def paper_to_bibtex(paper: Paper) -> str:
    first_author = "unknown"
    if paper.authors:
        tokens = re.findall(r"[A-Za-z\u4e00-\u9fff]+", paper.authors[0])
        if tokens:
            first_author = tokens[-1].lower()
    year = paper.year or "nd"
    title_word = "paper"
    title_tokens = re.findall(r"[A-Za-z0-9]+", paper.title)
    if title_tokens:
        title_word = title_tokens[0].lower()
    cite_key = f"{first_author}{year}{title_word}"

    authors_str = " and ".join(paper.authors) if paper.authors else "Unknown"
    fields = [
        f"  title = {{{paper.title}}}",
        f"  author = {{{authors_str}}}",
    ]
    if paper.year:
        fields.append(f"  year = {{{paper.year}}}")
    if paper.venue:
        fields.append(f"  journal = {{{paper.venue}}}")
    if paper.doi:
        fields.append(f"  doi = {{{paper.doi}}}")
    return f"@article{{{cite_key},\n" + ",\n".join(fields) + "\n}\n"


def search_pdf_text(pdf_path: Path, query: str, max_matches: int = 50) -> list[dict[str, object]]:
    """Case-insensitive full-text search across all pages of a local PDF, returning page numbers and snippets."""
    q = query.strip()
    if not q:
        return []
    q_low = q.lower()
    reader = PdfReader(str(pdf_path))
    results: list[dict[str, object]] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = re.sub(r"\s+", " ", (page.extract_text() or "")).strip()
        if not text:
            continue
        low = text.lower()
        pos = low.find(q_low)
        if pos == -1:
            continue
        count = low.count(q_low)
        start = max(0, pos - 45)
        end = min(len(text), pos + len(q) + 65)
        snippet = ("..." if start > 0 else "") + text[start:end] + ("..." if end < len(text) else "")
        results.append({"page_num": idx, "count": count, "snippet": snippet})
        if len(results) >= max_matches:
            break
    return results
