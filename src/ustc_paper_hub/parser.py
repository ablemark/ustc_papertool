"""Local PDF-to-Markdown extraction, thread-safe offline PNG page rendering (pypdfium2), and BibTeX formatter."""

from __future__ import annotations

from functools import lru_cache
import io
import re
import threading
from pathlib import Path

from pypdf import PdfReader

from .models import Paper

# PDFium C library is NOT thread-safe; serialize all pypdfium2 calls across FastAPI worker threads.
_PDFIUM_LOCK = threading.Lock()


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


@lru_cache(maxsize=96)
def _render_pdf_page_cached(pdf_path_str: str, mtime_ns: int, page_num: int, zoom_bucket: float) -> bytes:
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(pdf_path_str)
        page = None
        bitmap = None
        try:
            idx = page_num - 1
            if idx < 0 or idx >= len(doc):
                raise IndexError(f"Page {page_num} out of range (1..{len(doc)})")
            page = doc[idx]
            bitmap = page.render(scale=zoom_bucket)
            pil_image = bitmap.to_pil()
            buf = io.BytesIO()
            pil_image.save(buf, format="PNG")
            return buf.getvalue()
        finally:
            if bitmap is not None:
                try:
                    bitmap.close()
                except Exception:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            try:
                doc.close()
            except Exception:
                pass


def render_pdf_page_png(pdf_path: Path, page_num: int, zoom: float = 1.8) -> bytes:
    """Thread-safe, LRU-cached PDF page PNG renderer (1-indexed page_num)."""
    resolved = pdf_path.resolve()
    mtime_ns = resolved.stat().st_mtime_ns
    zoom_bucket = round(max(0.6, min(3.0, zoom)), 2)
    return _render_pdf_page_cached(str(resolved), mtime_ns, page_num, zoom_bucket)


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


def locate_text_bbox_in_pdf(
    pdf_path: Path, page_num: int, quote_text: str
) -> tuple[float, float, float, float] | None:
    """
    Find exact normalized top-left bounding box (x, y, w, h) in [0, 1] for a quote on a PDF page.
    Thread-safe via _PDFIUM_LOCK. Falls back to shorter phrase prefix if quote spans line breaks.
    """
    import pypdfium2 as pdfium

    clean = re.sub(r"\s+", " ", quote_text).strip()
    if len(clean) < 2:
        return None

    # Candidate substrings: full quote, first 48 chars, first 5 words, first 3 words
    words = clean.split(" ")
    candidates = [clean]
    if len(clean) > 48:
        candidates.append(clean[:48])
    if len(words) > 5:
        candidates.append(" ".join(words[:5]))
    if len(words) > 3:
        candidates.append(" ".join(words[:3]))

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(pdf_path))
        page = None
        tp = None
        try:
            idx = page_num - 1
            if idx < 0 or idx >= len(doc):
                return None
            page = doc[idx]
            pw, ph = page.get_size()
            if pw <= 0 or ph <= 0:
                return None
            tp = page.get_textpage()

            for cand in candidates:
                if len(cand) < 2:
                    continue
                searcher = tp.search(cand, match_case=False)
                hit = searcher.get_next()
                if not hit:
                    continue
                char_idx, char_cnt = hit
                n_rects = tp.count_rects(char_idx, char_cnt)
                if n_rects <= 0:
                    continue
                lefts, bottoms, rights, tops = [], [], [], []
                for i in range(n_rects):
                    l, b, r, t = tp.get_rect(i)
                    lefts.append(l)
                    bottoms.append(b)
                    rights.append(r)
                    tops.append(t)
                min_l, min_b, max_r, max_t = min(lefts), min(bottoms), max(rights), max(tops)
                nx = max(0.0, min(1.0, (min_l - 2.0) / pw))
                ny = max(0.0, min(1.0, (ph - max_t - 2.0) / ph))
                nw = max(0.02, min(1.0 - nx, (max_r - min_l + 4.0) / pw))
                nh = max(0.015, min(1.0 - ny, (max_t - min_b + 4.0) / ph))
                return (round(nx, 4), round(ny, 4), round(nw, 4), round(nh, 4))
            return None
        finally:
            if tp is not None:
                try:
                    tp.close()
                except Exception:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            try:
                doc.close()
            except Exception:
                pass


def export_annotated_pdf(pdf_path: Path, annotations: list) -> bytes:
    """Burn spatial highlights/boxes and sticky comments into a standard PDF file."""
    from pypdf import PdfWriter
    from pypdf.annotations import Highlight, Text
    from pypdf.generic import ArrayObject, FloatObject

    color_hex = {
        "yellow": "fff066",
        "green": "86efac",
        "blue": "93c5fd",
        "pink": "f9a8d4",
    }

    reader = PdfReader(str(pdf_path))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)

    for ann in annotations:
        p_idx = int(ann.page_num) - 1
        if p_idx < 0 or p_idx >= len(writer.pages):
            continue
        page = writer.pages[p_idx]
        pw = float(page.mediabox.width)
        ph = float(page.mediabox.height)
        x = ann.x if ann.x is not None else 0.08
        y = ann.y if ann.y is not None else 0.12
        w = ann.w if ann.w is not None else 0.35
        h = ann.h if ann.h is not None else 0.03

        x1 = max(0.0, min(pw, x * pw))
        x2 = max(x1 + 8.0, min(pw, (x + w) * pw))
        y2 = max(0.0, min(ph, ph - y * ph))
        y1 = max(0.0, min(y2 - 6.0, ph - (y + h) * ph))
        hex_col = color_hex.get(ann.color, "fff066")

        try:
            if ann.kind in ("box", "highlight") and ann.w and ann.h:
                quad = ArrayObject([
                    FloatObject(x1), FloatObject(y2),
                    FloatObject(x2), FloatObject(y2),
                    FloatObject(x1), FloatObject(y1),
                    FloatObject(x2), FloatObject(y1),
                ])
                hl = Highlight(rect=(x1, y1, x2, y2), quad_points=quad, highlight_color=hex_col)
                writer.add_annotation(page_number=p_idx, annotation=hl)
            note_body = (ann.comment or ann.quote_text or "").strip()
            if note_body:
                sticky = Text(
                    text=note_body,
                    rect=(max(0.0, x2 - 18.0), max(0.0, y2 - 18.0), x2, y2),
                    open=False,
                )
                writer.add_annotation(page_number=p_idx, annotation=sticky)
        except Exception:
            continue

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@lru_cache(maxsize=96)
def _extract_page_spans_cached(pdf_path_str: str, mtime_ns: int, page_num: int) -> tuple[dict[str, object], ...]:
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(pdf_path_str)
        page = None
        tp = None
        try:
            idx = page_num - 1
            if idx < 0 or idx >= len(doc):
                return ()
            page = doc[idx]
            pw, ph = page.get_size()
            if pw <= 0 or ph <= 0:
                return ()
            tp = page.get_textpage()
            n_chars = tp.count_chars()
            if n_chars <= 0:
                return ()
            n_rects = min(tp.count_rects(0, n_chars), 500)
            spans: list[dict[str, object]] = []
            for i in range(n_rects):
                l, b, r, t = tp.get_rect(i)
                txt = re.sub(r"\s+", " ", (tp.get_text_bounded(l - 1, b - 1, r + 1, t + 1) or "")).strip()
                if not txt:
                    continue
                nx = max(0.0, min(1.0, l / pw))
                ny = max(0.0, min(1.0, (ph - t) / ph))
                nw = max(0.005, min(1.0 - nx, (r - l) / pw))
                nh = max(0.008, min(1.0 - ny, (t - b) / ph))
                spans.append({
                    "x": round(nx, 4),
                    "y": round(ny, 4),
                    "w": round(nw, 4),
                    "h": round(nh, 4),
                    "text": txt,
                })
            return tuple(spans)
        finally:
            if tp is not None:
                try:
                    tp.close()
                except Exception:
                    pass
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            try:
                doc.close()
            except Exception:
                pass


def get_pdf_page_spans(pdf_path: Path, page_num: int) -> list[dict[str, object]]:
    """Return normalized line-level text spans for overlaying a selectable text layer on a PDF page."""
    resolved = pdf_path.resolve()
    return list(_extract_page_spans_cached(str(resolved), resolved.stat().st_mtime_ns, page_num))


def extract_page_paragraphs(pdf_path: Path, page_num: int, max_paragraphs: int = 14) -> list[str]:
    """Split a PDF page's extracted text into clean readable paragraphs for bilingual translation."""
    raw = get_pdf_page_text(pdf_path, page_num)
    if not raw:
        return []
    blocks = re.split(r"\n\s*\n+", raw)
    paragraphs: list[str] = []
    for blk in blocks:
        # Merge single line breaks inside a paragraph cleanly
        merged = re.sub(r"(?<!-)\n", " ", blk).replace("-\n", "")
        merged = re.sub(r"\s+", " ", merged).strip()
        if len(merged) >= 18:
            paragraphs.append(merged)
    if not paragraphs and raw.strip():
        paragraphs = [re.sub(r"\s+", " ", raw).strip()]
    return paragraphs[:max_paragraphs]


def extract_glossary_offline(pdf_path: Path, max_pages: int = 12) -> list[dict[str, object]]:
    """
    Fast offline heuristic extraction of acronyms like 'Mixture of Experts (MoE)' or 'MoE (Mixture of Experts)'
    along with the first page number where each term is defined.
    """
    reader = PdfReader(str(pdf_path))
    found: dict[str, dict[str, object]] = {}
    pat_full_abbr = re.compile(r"([A-Z][A-Za-z0-9\-]+(?:\s+[A-Za-z0-9\-]+){1,5})\s*\(([A-Z][A-Za-z0-9\-]{1,10})\)")
    pat_abbr_full = re.compile(r"\b([A-Z][A-Z0-9\-]{1,10})\s*\(([A-Za-z][A-Za-z0-9\-\s]{4,55})\)")

    for page_idx, page in enumerate(reader.pages[:max_pages], start=1):
        text = re.sub(r"\s+", " ", (page.extract_text() or ""))
        for full, abbr in pat_full_abbr.findall(text):
            if abbr not in found and len(abbr) >= 2:
                found[abbr] = {"term": abbr, "meaning": full.strip(), "page": page_idx}
        for abbr, full in pat_abbr_full.findall(text):
            if abbr not in found and not abbr.isdigit():
                found[abbr] = {"term": abbr, "meaning": full.strip(), "page": page_idx}
    return list(found.values())[:40]
