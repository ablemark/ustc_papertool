"""Core unit tests for USTC Paper Hub MVP."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfWriter

from ustc_paper_hub.config import Settings
from ustc_paper_hub.downloader import DownloadManager, build_safe_filename
from ustc_paper_hub.models import DownloadRequest, Paper
from ustc_paper_hub.parser import extract_pdf_to_markdown, paper_to_bibtex
from ustc_paper_hub.search import deduplicate_papers, reconstruct_openalex_abstract
from ustc_paper_hub.storage import LibraryStorage


class TestCorePipeline(unittest.TestCase):
    def test_reconstruct_openalex_abstract(self) -> None:
        inv = {"Quantum": [0], "computing": [1], "at": [2], "USTC": [3]}
        self.assertEqual(reconstruct_openalex_abstract(inv), "Quantum computing at USTC")

    def test_deduplicate_merges_oa_and_abstract(self) -> None:
        p1 = Paper(paper_id="doi:10.1000/abc", doi="10.1000/abc", title="Test Paper", cited_by_count=10)
        p2 = Paper(
            paper_id="arxiv:2501.00001",
            arxiv_id="2501.00001",
            title="Test Paper!",
            abstract="Full abstract",
            oa_pdf_url="https://arxiv.org/pdf/2501.00001.pdf",
            cited_by_count=2,
        )
        merged = deduplicate_papers([p1, p2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].oa_pdf_url, "https://arxiv.org/pdf/2501.00001.pdf")
        self.assertEqual(merged[0].abstract, "Full abstract")
        self.assertEqual(merged[0].cited_by_count, 10)

    def test_storage_fts_and_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = LibraryStorage(Path(tmp) / "lib.db")
            p = Paper(
                paper_id="doi:10.1234/test",
                doi="10.1234/test",
                title="Attention Is All You Need",
                authors=["Ashish Vaswani"],
                year=2017,
                abstract="Transformer architecture for sequence transduction.",
            )
            storage.upsert_paper(p, fulltext="Scaled dot-product attention mechanism.")
            found = storage.search_local("Transformer")
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].doi, "10.1234/test")

            storage.log_download(p.paper_id, "downloaded_oa", "downloaded_oa")
            self.assertEqual(storage.count_today_downloads(), 1)

    def test_batch_download_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(data_dir=Path(tmp), batch_confirm_threshold=3)
            storage = LibraryStorage(cfg.db_path)
            dm = DownloadManager(cfg, storage)
            req = DownloadRequest(paper_ids=["p1", "p2", "p3", "p4"], confirm_batch=False)
            res = asyncio.run(dm.download_batch(req))
            self.assertTrue(all(r.status == "needs_confirmation" for r in res.results))

    def test_bibtex_and_filename_and_pdf_parser(self) -> None:
        p = Paper(
            paper_id="doi:10.1000/xyz",
            doi="10.1000/xyz",
            title="Large Language Models for Science",
            authors=["Jane Doe", "John Smith"],
            year=2025,
            venue="Nature",
        )
        self.assertEqual(build_safe_filename(p), "2025_Doe_Large_Language_Models_for_Science.pdf")
        bib = paper_to_bibtex(p)
        self.assertIn("@article{doe2025large,", bib)
        self.assertIn("doi = {10.1000/xyz}", bib)

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "sample.pdf"
            md_path = Path(tmp) / "sample.md"
            writer = PdfWriter()
            writer.add_blank_page(width=300, height=300)
            with pdf_path.open("wb") as f:
                writer.write(f)
            md = extract_pdf_to_markdown(pdf_path, md_path)
            self.assertIn("## Page 1", md)
            self.assertTrue(md_path.exists())


if __name__ == "__main__":
    unittest.main()


class TestWebUIAsset(unittest.TestCase):
    def test_static_ui_exists_and_wires_api_endpoints(self) -> None:
        ui_path = Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "index.html"
        self.assertTrue(ui_path.exists())
        html = ui_path.read_text(encoding="utf-8")
        for endpoint in ("/api/search", "/api/papers", "/api/download", "/api/stats", "/markdown", "/bibtex"):
            self.assertIn(endpoint, html)


class TestDesktopPackaging(unittest.TestCase):
    def test_resolve_static_index_and_port_finder(self) -> None:
        from ustc_paper_hub.api import resolve_static_index
        from ustc_paper_hub.desktop import find_available_port

        self.assertTrue(resolve_static_index().exists())
        port = find_available_port("127.0.0.1", 18765)
        self.assertGreaterEqual(port, 18765)


class TestPublisherAdapters(unittest.TestCase):
    def test_adapter_routing_and_direct_pdf_urls(self) -> None:
        from ustc_paper_hub.adapters import resolve_adapter

        ieee = resolve_adapter("https://ieeexplore.ieee.org/document/9876543")
        self.assertEqual(ieee.name, "IEEE Xplore")
        self.assertEqual(
            ieee.derive_pdf_url("https://ieeexplore.ieee.org/document/9876543"),
            "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber=9876543",
        )

        acm = resolve_adapter("https://dl.acm.org/doi/10.1145/3581783.3612000")
        self.assertEqual(acm.name, "ACM Digital Library")
        self.assertEqual(
            acm.derive_pdf_url("https://dl.acm.org/doi/10.1145/3581783.3612000"),
            "https://dl.acm.org/doi/pdf/10.1145/3581783.3612000",
        )

        nature = resolve_adapter("https://www.nature.com/articles/s41586-024-07421-0")
        self.assertEqual(nature.name, "Nature")
        self.assertEqual(
            nature.derive_pdf_url("https://www.nature.com/articles/s41586-024-07421-0"),
            "https://www.nature.com/articles/s41586-024-07421-0.pdf",
        )

        elsevier = resolve_adapter("https://www.sciencedirect.com/science/article/pii/S000437022400001X")
        self.assertEqual(elsevier.name, "Elsevier ScienceDirect")

        cnki = resolve_adapter("https://kns.cnki.net/kcms2/article/abstract?v=abc")
        self.assertEqual(cnki.name, "CNKI 中国知网")

        other = resolve_adapter("https://example.org/paper/123")
        self.assertEqual(other.name, "Generic Publisher")

    def test_human_intervention_detection(self) -> None:
        from ustc_paper_hub.adapters import detect_human_intervention

        self.assertIsNotNone(detect_human_intervention("https://id.ustc.edu.cn/cas/login"))
        self.assertIsNotNone(detect_human_intervention("https://kns.cnki.net/verify", "请完成滑块安全验证"))
        self.assertIsNone(detect_human_intervention("https://www.nature.com/articles/s41586-024-07421-0", "Abstract"))


class TestOneClickConfig(unittest.TestCase):
    def test_settings_persistence_and_mcp_config(self) -> None:
        from ustc_paper_hub.api import build_mcp_client_config

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Settings(data_dir=Path(tmp))
            cfg.save_persisted({"unpaywall_email": "alice@mail.ustc.edu.cn", "daily_download_limit": 30})

            reloaded = Settings(data_dir=Path(tmp)).load_persisted()
            self.assertEqual(reloaded.unpaywall_email, "alice@mail.ustc.edu.cn")
            self.assertEqual(reloaded.daily_download_limit, 30)

            mcp_cfg = build_mcp_client_config(reloaded)
            self.assertIn("ustc-paper-hub", mcp_cfg["mcpServers"])
            self.assertEqual(
                mcp_cfg["mcpServers"]["ustc-paper-hub"]["env"]["USTC_PAPER_UNPAYWALL_EMAIL"],
                "alice@mail.ustc.edu.cn",
            )


class TestWindowsBatchSafety(unittest.TestCase):
    def test_all_bat_files_are_pure_ascii_and_crlf(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        bat_files = list(repo_root.glob("*.bat"))
        self.assertGreaterEqual(len(bat_files), 2)
        for bf in bat_files:
            raw = bf.read_bytes()
            raw.decode("ascii")  # Must be strict ASCII so GBK cmd.exe never corrupts lines
            self.assertIn(b"\r\n", raw, f"{bf.name} must use CRLF")
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), f"{bf.name} has bare LF")


class TestAuditRegressions(unittest.TestCase):
    def test_fts5_handles_special_chars_and_dois(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = LibraryStorage(Path(tmp) / "fts.db")
            p = Paper(
                paper_id="doi:10.1109/iccv-2023.001",
                doi="10.1109/iccv-2023.001",
                title="C++ & Diffusion-Transformer Systems",
                abstract="Benchmarking 10.1109/iccv-2023.001 on edge devices.",
            )
            storage.upsert_paper(p)
            # None of these should raise sqlite3.OperationalError
            self.assertEqual(len(storage.search_local("10.1109/iccv-2023.001")), 1)
            self.assertEqual(len(storage.search_local("Diffusion-Transformer")), 1)
            self.assertEqual(len(storage.search_local("C++")), 1)

    def test_desktop_entry_has_no_relative_imports(self) -> None:
        desktop_src = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "desktop.py").read_text(encoding="utf-8")
        self.assertNotIn("from .", desktop_src)
        self.assertIn("log_config=None", desktop_src)


class TestV11Fixes(unittest.TestCase):
    def test_extract_pdf_url_from_html_landing_page(self) -> None:
        from ustc_paper_hub.downloader import extract_pdf_url_from_html

        html = '<html><head><meta name="citation_pdf_url" content="/articles/12345.pdf"></head></html>'
        self.assertEqual(
            extract_pdf_url_from_html(html, "https://example.org/articles/12345"),
            "https://example.org/articles/12345.pdf",
        )

    def test_ui_has_open_folder_and_open_pdf(self) -> None:
        ui_path = Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "index.html"
        html = ui_path.read_text(encoding="utf-8")
        self.assertIn("/api/open-folder", html)
        self.assertIn("/open-pdf", html)
        self.assertIn("set-pdf-dir", html)


class TestSearchEngineV12(unittest.TestCase):
    def test_detect_publisher_by_doi_prefix(self) -> None:
        from ustc_paper_hub.search import detect_publisher

        self.assertEqual(detect_publisher(doi="10.1109/cvpr.2024.0001"), "IEEE Xplore")
        self.assertEqual(detect_publisher(doi="10.1145/3581783.3612000"), "ACM DL")
        self.assertEqual(detect_publisher(doi="10.1038/s41586-024-07421-0"), "Nature")
        self.assertEqual(detect_publisher(doi="10.1016/j.artint.2024.104120"), "Elsevier")
        self.assertEqual(detect_publisher(doi="10.1007/s11263-024-0001"), "Springer")
        self.assertEqual(detect_publisher(arxiv_id="2212.09748"), "arXiv")

    def test_composite_ranking_and_dedup_keeps_best_publisher_and_sources(self) -> None:
        from ustc_paper_hub.models import SearchRequest
        from ustc_paper_hub.search import deduplicate_papers, rank_papers

        p_arxiv = Paper(
            paper_id="arxiv:2212.09748",
            arxiv_id="2212.09748",
            title="Scalable Diffusion Models with Transformers",
            publisher="arXiv",
            oa_pdf_url="https://arxiv.org/pdf/2212.09748.pdf",
            cited_by_count=5,
            year=2022,
            source="arxiv",
            sources_hit=["arxiv"],
        )
        p_ieee = Paper(
            paper_id="doi:10.1109/iccv51070.2023.00387",
            doi="10.1109/iccv51070.2023.00387",
            title="Scalable Diffusion Models with Transformers",
            publisher="IEEE Xplore",
            cited_by_count=2400,
            year=2023,
            source="openalex",
            sources_hit=["openalex"],
        )
        p_other = Paper(
            paper_id="doi:10.1000/unrelated",
            doi="10.1000/unrelated",
            title="Unrelated Topic",
            publisher="Other",
            cited_by_count=10,
            year=2020,
            source="crossref",
            sources_hit=["crossref"],
        )
        merged = deduplicate_papers([p_arxiv, p_ieee, p_other])
        self.assertEqual(len(merged), 2)
        ranked = rank_papers(merged, SearchRequest(query="diffusion transformers", sort_by="relevance"))
        self.assertEqual(ranked[0].publisher, "IEEE Xplore")
        self.assertEqual(ranked[0].oa_pdf_url, "https://arxiv.org/pdf/2212.09748.pdf")
        self.assertEqual(set(ranked[0].sources_hit), {"arxiv", "openalex"})


class TestV20ClosedLoop(unittest.TestCase):
    def test_collections_metadata_and_notes_sync(self) -> None:
        from ustc_paper_hub.models import PaperUpdateRequest

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            storage = LibraryStorage(tmp_path / "lib.db")
            col = storage.create_collection("Diffusion Survey")
            self.assertEqual(col.name, "Diffusion Survey")

            p = Paper(
                paper_id="doi:10.1109/cvpr.2024.0001",
                doi="10.1109/cvpr.2024.0001",
                title="Fast Latent Diffusion",
                publisher="IEEE Xplore",
            )
            storage.upsert_paper(p)
            updated = storage.update_paper_meta(
                p.paper_id,
                PaperUpdateRequest(
                    reading_status="reading",
                    starred=True,
                    tags=["diffusion", "fast"],
                    collection_id=col.id,
                ),
            )
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.reading_status, "reading")
            self.assertTrue(updated.starred)
            self.assertEqual(updated.collection_id, col.id)
            self.assertEqual(updated.tags, ["diffusion", "fast"])

            # Filter by collection & starred
            in_col = storage.list_papers(collection_id=col.id, starred=True)
            self.assertEqual(len(in_col), 1)

            # Save note to local .md file and verify FTS5 indexes note content
            saved = storage.save_note(p.paper_id, "## 核心创新\n引入蒸馏采样器加速 4 倍。", tmp_path / "notes")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertTrue(Path(saved[1]).exists())
            found = storage.search_local("蒸馏采样器")
            self.assertEqual(len(found), 1)


class TestV21ReaderStudio(unittest.TestCase):
    def test_search_cache_separated_from_user_library_and_annotations_crud(self) -> None:
        from ustc_paper_hub.models import AnnotationCreate, AnnotationUpdate

        with tempfile.TemporaryDirectory() as tmp:
            storage = LibraryStorage(Path(tmp) / "lib.db")
            p_cache = Paper(paper_id="doi:10.1000/cache", title="Cached Search Result")
            p_lib = Paper(
                paper_id="doi:10.1000/saved",
                title="Downloaded Library Paper",
                local_pdf_path="/tmp/fake.pdf",
                in_library=True,
            )
            storage.upsert_paper(p_cache, in_library=False)
            storage.upsert_paper(p_lib, in_library=True)

            # Library view should ONLY return in_library=1 papers
            lib_papers = storage.list_papers(library_only=True)
            self.assertEqual([p.paper_id for p in lib_papers], ["doi:10.1000/saved"])

            # Annotations CRUD
            ann = storage.create_annotation(
                p_lib.paper_id,
                AnnotationCreate(page_num=3, color="green", quote_text="Key theorem", comment="Very useful"),
            )
            self.assertIsNotNone(ann)
            assert ann is not None
            updated = storage.update_annotation(ann.id, AnnotationUpdate(comment="Updated note"))
            self.assertEqual(updated.comment, "Updated note")
            self.assertEqual(len(storage.list_annotations(p_lib.paper_id)), 1)
            self.assertTrue(storage.delete_annotation(ann.id))
            self.assertEqual(len(storage.list_annotations(p_lib.paper_id)), 0)

    def test_reader_html_asset_exists(self) -> None:
        reader = Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "reader.html"
        self.assertTrue(reader.exists())
        text = reader.read_text(encoding="utf-8")
        self.assertIn("/annotations", text)
        self.assertIn("/api/pdf/page-image?paper_id=", text)
        self.assertNotIn("<iframe", text)


class TestV22Stability(unittest.TestCase):
    def test_offline_pdf_png_render_and_stealth_flags(self) -> None:
        from ustc_paper_hub.parser import get_pdf_page_count, render_pdf_page_png

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "page.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            with pdf_path.open("wb") as f:
                writer.write(f)
            self.assertEqual(get_pdf_page_count(pdf_path), 1)
            png = render_pdf_page_png(pdf_path, 1, zoom=1.0)
            self.assertTrue(png.startswith(b"\x89PNG"))

        dl_src = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "downloader.py").read_text(encoding="utf-8")
        self.assertIn("AutomationControlled", dl_src)
        self.assertIn("--enable-automation", dl_src)


class TestV23ReaderPro(unittest.TestCase):
    def test_pdf_search_and_ui_wiring(self) -> None:
        from ustc_paper_hub.parser import search_pdf_text

        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "empty.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            with pdf_path.open("wb") as f:
                writer.write(f)
            self.assertEqual(search_pdf_text(pdf_path, "nonexistent"), [])

        reader_html = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "reader.html").read_text(encoding="utf-8")
        self.assertIn("/pdf-search?q=", reader_html)
        self.assertIn("IntersectionObserver", reader_html)

        index_html = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/open-source", index_html)


class TestV24Fixes(unittest.TestCase):
    def test_strict_waf_and_pypdfium2_raw_bundling(self) -> None:
        from ustc_paper_hub.adapters import is_strict_waf_url

        self.assertTrue(is_strict_waf_url("https://www.opticsjournal.net/Articles/OJa5e72269e052e684/FullText"))
        self.assertFalse(is_strict_waf_url("https://www.nature.com/articles/s41586-024-07421-0"))

        spec_src = (Path(__file__).resolve().parents[1] / "ustc-paper-hub.spec").read_text(encoding="utf-8")
        self.assertIn("collect_all('pypdfium2_raw')", spec_src)


class TestV30AIStudio(unittest.TestCase):
    def test_spatial_annotations_and_mcp_editing_tools(self) -> None:
        from ustc_paper_hub.models import AnnotationCreate, AnnotationUpdate

        with tempfile.TemporaryDirectory() as tmp:
            storage = LibraryStorage(Path(tmp) / "lib.db")
            p = Paper(paper_id="doi:10.1000/v3", title="Spatial Annotation Test", in_library=True)
            storage.upsert_paper(p, in_library=True)

            box = storage.create_annotation(
                p.paper_id,
                AnnotationCreate(page_num=2, kind="box", color="blue", x=0.1, y=0.2, w=0.5, h=0.15, comment="Core formula"),
            )
            self.assertIsNotNone(box)
            assert box is not None
            self.assertEqual(box.kind, "box")
            self.assertAlmostEqual(box.x or 0.0, 0.1)

            pin = storage.create_annotation(
                p.paper_id,
                AnnotationCreate(page_num=4, kind="pin", color="pink", x=0.75, y=0.33, comment="Check baseline"),
            )
            self.assertIsNotNone(pin)
            assert pin is not None
            updated = storage.update_annotation(pin.id, AnnotationUpdate(comment="Verified baseline", x=0.8))
            self.assertEqual(updated.comment, "Verified baseline")
            self.assertAlmostEqual(updated.x or 0.0, 0.8)

        mcp_src = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "mcp_server.py").read_text(encoding="utf-8")
        for tool_name in ("add_paper_annotation", "update_paper_annotation", "delete_paper_annotation", "translate_academic_text", "create_collection"):
            self.assertIn(f"def {tool_name}", mcp_src)


class TestV31ZoteroAnimeUI(unittest.TestCase):
    def test_zero_overlap_pdf_pages_and_zotero_rails(self) -> None:
        reader = (Path(__file__).resolve().parents[1] / "src" / "ustc_paper_hub" / "static" / "reader.html").read_text(encoding="utf-8")
        self.assertIn("flex: 0 0 auto;", reader)
        self.assertIn("btn-toggle-left", reader)
        self.assertIn("btn-toggle-right", reader)
        self.assertIn("thumb-list", reader)
