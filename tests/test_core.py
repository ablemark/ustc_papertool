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
