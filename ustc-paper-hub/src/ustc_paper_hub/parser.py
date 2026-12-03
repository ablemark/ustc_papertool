"""Local PDF-to-Markdown extraction and BibTeX formatter."""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

from .models import Paper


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
