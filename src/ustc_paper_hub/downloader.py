"""Rate-limited OA-first downloader with local USTC Shibboleth browser bridge."""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import re
import time
import webbrowser
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin

import httpx

from .adapters import detect_human_intervention, is_strict_waf_url, resolve_adapter
from .config import Settings
from .models import DownloadBatchResponse, DownloadItemResult, DownloadRequest, Paper
from .parser import extract_pdf_to_markdown
from .storage import LibraryStorage


def build_safe_filename(paper: Paper) -> str:
    year = str(paper.year or "nd")
    first_author = "anon"
    if paper.authors:
        parts = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", paper.authors[0])
        if parts:
            first_author = parts[-1]
    short_title = "_".join(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", paper.title)[:6]) or "paper"
    raw = f"{year}_{first_author}_{short_title}"
    return re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", raw)[:100] + ".pdf"


def preferred_browser_channels() -> tuple[Optional[str], ...]:
    """On Windows, prefer built-in Edge first so the installer needs no 240MB bundled Chromium."""
    if os.name == "nt":
        return ("msedge", "chrome", None)
    return (None, "chrome", "msedge")


def extract_pdf_url_from_html(html: str, base_url: str) -> Optional[str]:
    """Extract PDF download URL from HTML landing pages (e.g., citation_pdf_url meta tag)."""
    patterns = (
        r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
        r'href=["\']([^"\']+\.pdf(?:\?[^"\']*)?)["\']',
    )
    for pat in patterns:
        m = re.search(pat, html, flags=re.IGNORECASE)
        if m:
            return urljoin(base_url, m.group(1).strip())
    return None


class UnpaywallResolver:
    def __init__(self, email: str):
        self.email = email

    async def resolve_pdf_url(self, doi: str, client: httpx.AsyncClient) -> Optional[str]:
        if not doi or "@" not in self.email:
            return None
        url = f"https://api.unpaywall.org/v2/{doi}"
        resp = await client.get(url, params={"email": self.email}, timeout=15.0)
        if resp.status_code != 200:
            return None
        data = resp.json()
        best = data.get("best_oa_location") or {}
        return best.get("url_for_pdf") or best.get("url")


class USTCBridgeDownloader:
    """
    Local-only Playwright persistent browser bridge using sync_playwright() in a worker thread
    (immune to Windows Uvicorn event-loop subprocess restrictions).
    """

    def __init__(self, settings: Settings):
        self.settings = settings

    def _launch_sync_context(self, playwright_obj: Any, accept_downloads: bool = True):
        last_err: Optional[Exception] = None
        for channel in preferred_browser_channels():
            kwargs: dict[str, Any] = {
                "user_data_dir": str(self.settings.browser_profile_dir),
                "headless": False,
                "accept_downloads": accept_downloads,
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            }
            if channel:
                kwargs["channel"] = channel
            try:
                ctx = playwright_obj.chromium.launch_persistent_context(**kwargs)
                ctx.add_init_script(
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                )
                return ctx
            except Exception as exc:
                last_err = exc
        raise RuntimeError(
            f"无法启动本地浏览器（请先关闭之前打开的校内登录浏览器窗口再重试）：{last_err}"
        )

    def interactive_login(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("未安装 playwright，请运行: pip install -e '.[bridge]'") from exc

        self.settings.ensure_dirs()
        with sync_playwright() as p:
            context = self._launch_sync_context(p, accept_downloads=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(self.settings.ustc_idp_portal_url, wait_until="domcontentloaded", timeout=45000)
            try:
                page.wait_for_event("close", timeout=0)
            except Exception:
                pass
            finally:
                try:
                    context.close()
                except Exception:
                    pass

    def _wait_if_manual_needed_sync(self, page: Any, timeout_sec: int = 90) -> None:
        snippet = ""
        try:
            snippet = (page.inner_text("body") or "")[:800]
        except Exception:
            pass
        reason = detect_human_intervention(page.url, snippet)
        if not reason:
            return
        print(f"[需要人工协助] {reason}（最多等待 {timeout_sec} 秒）")
        for _ in range(timeout_sec // 2):
            time.sleep(2)
            try:
                cur_text = (page.inner_text("body") or "")[:800]
            except Exception:
                cur_text = ""
            if not detect_human_intervention(page.url, cur_text):
                return

    def download_by_doi_sync(self, doi_or_url: str, target_path: Path) -> tuple[bool, str]:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return False, "当前环境未包含 playwright 浏览器桥接组件。"

        self.settings.ensure_dirs()
        target_url = doi_or_url if doi_or_url.startswith("http") else f"https://doi.org/{doi_or_url}"

        try:
            with sync_playwright() as p:
                context = self._launch_sync_context(p, accept_downloads=True)
                saved = {"ok": False}

                def _handle_download(dl: Any) -> None:
                    try:
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        dl.save_as(str(target_path))
                        if target_path.exists() and target_path.stat().st_size > 1024:
                            saved["ok"] = True
                    except Exception:
                        pass

                context.on("page", lambda pg: pg.on("download", _handle_download))
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.on("download", _handle_download)

                    if is_strict_waf_url(target_url):
                        webbrowser.open(target_url)
                        return False, "该站点存在强 WAF 风控，已自动用你的系统浏览器打开；下载 PDF 后点击卡片上的「绑定刚下载」即可一键入库。"

                    page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                    time.sleep(1.5)

                    if is_strict_waf_url(page.url):
                        final_url = page.url
                        webbrowser.open(final_url)
                        return False, "检测到强 WAF 站点（如 opticsjournal.net），已改用你的系统浏览器打开；下载后点击「绑定刚下载」即可自动归档。"

                    self._wait_if_manual_needed_sync(page)

                    if saved["ok"]:
                        return True, "已通过校内浏览器捕获下载。"

                    adapter = resolve_adapter(page.url)

                    # Step 1: Fast authenticated direct PDF fetch (IEEE / ACM / Nature)
                    direct_url = adapter.derive_pdf_url(page.url)
                    if direct_url:
                        api_resp = context.request.get(direct_url, timeout=30000)
                        if api_resp.ok:
                            body = api_resp.body()
                            ctype = (api_resp.headers.get("content-type") or "").lower()
                            if "pdf" in ctype or body.startswith(b"%PDF"):
                                target_path.parent.mkdir(parents=True, exist_ok=True)
                                target_path.write_bytes(body)
                                if target_path.stat().st_size > 1024:
                                    return True, f"已通过 {adapter.name} 校内权限直下。"

                    # Step 2: Click publisher PDF button
                    for selector in adapter.pdf_selectors:
                        locator = page.locator(selector).first
                        if locator.count() > 0:
                            try:
                                locator.click(timeout=8000)
                                for _ in range(15):
                                    if saved["ok"]:
                                        return True, f"已通过 {adapter.name} 下载完成。"
                                    time.sleep(1)
                            except Exception:
                                continue

                    # Step 3: If auto-click didn't trigger download, wait up to 45s for user to click PDF in browser
                    for _ in range(45):
                        if saved["ok"]:
                            return True, "已自动捕获你在浏览器中点击下载的 PDF。"
                        if page.is_closed():
                            break
                        time.sleep(1)

                    return False, f"已打开 {adapter.name} 页面（{page.url}），但未捕获到 PDF 下载；请确认校内权限有效或手动点击页面上的 PDF 按钮。"
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            return False, f"校内浏览器启动或跳转失败：{exc}"

    async def download_by_doi(self, doi_or_url: str, target_path: Path) -> tuple[bool, str]:
        return await asyncio.to_thread(self.download_by_doi_sync, doi_or_url, target_path)


class DownloadManager:
    def __init__(self, settings: Settings, storage: LibraryStorage):
        self.settings = settings
        self.storage = storage
        self.unpaywall = UnpaywallResolver(settings.unpaywall_email)
        self.ustc_bridge = USTCBridgeDownloader(settings)
        self._serial_lock = asyncio.Lock()

    async def _download_pdf_http(self, url: str, target_path: Path, client: httpx.AsyncClient) -> bool:
        resp = await client.get(url, timeout=30.0)
        if resp.status_code != 200:
            return False
        content_type = resp.headers.get("content-type", "").lower()
        if "pdf" in content_type or resp.content.startswith(b"%PDF"):
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(resp.content)
            return target_path.stat().st_size > 1024

        # If OpenAlex/Unpaywall gave an HTML landing page, extract citation_pdf_url and retry once
        if "html" in content_type:
            pdf_link = extract_pdf_url_from_html(resp.text, str(resp.url))
            if pdf_link and pdf_link != url:
                resp2 = await client.get(pdf_link, timeout=30.0)
                if resp2.status_code == 200 and (
                    "pdf" in resp2.headers.get("content-type", "").lower() or resp2.content.startswith(b"%PDF")
                ):
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    target_path.write_bytes(resp2.content)
                    return target_path.stat().st_size > 1024
        return False

    async def download_batch(self, req: DownloadRequest) -> DownloadBatchResponse:
        self.settings.ensure_dirs()
        results: list[DownloadItemResult] = []

        if len(req.paper_ids) > self.settings.batch_confirm_threshold and not req.confirm_batch:
            for pid in req.paper_ids:
                results.append(
                    DownloadItemResult(
                        paper_id=pid,
                        status="needs_confirmation",
                        message=(
                            f"一次请求 {len(req.paper_ids)} 篇论文超过安全阈值 "
                            f"({self.settings.batch_confirm_threshold})，请人工确认后将 confirm_batch=True。"
                        ),
                    )
                )
            return DownloadBatchResponse(
                results=results,
                today_download_count=self.storage.count_today_downloads(),
                daily_limit=self.settings.daily_download_limit,
            )

        async with self._serial_lock:
            async with httpx.AsyncClient(
                headers={"User-Agent": "ustc-paper-hub/1.1.0 (local-academic-assistant)"},
                follow_redirects=True,
            ) as client:
                for idx, pid in enumerate(req.paper_ids):
                    paper = self.storage.get_paper(pid)
                    if not paper:
                        results.append(
                            DownloadItemResult(
                                paper_id=pid,
                                status="not_found",
                                message="本地库未找到该论文，请先调用 search_papers 检索入库。",
                            )
                        )
                        continue

                    if paper.local_pdf_path and Path(paper.local_pdf_path).exists():
                        results.append(
                            DownloadItemResult(
                                paper_id=paper.paper_id,
                                status="already_exists",
                                local_pdf_path=paper.local_pdf_path,
                                local_md_path=paper.local_md_path,
                                message=f"本地已存在：{paper.local_pdf_path}",
                            )
                        )
                        continue

                    if self.storage.count_today_downloads() >= self.settings.daily_download_limit:
                        results.append(
                            DownloadItemResult(
                                paper_id=paper.paper_id,
                                status="quota_exceeded",
                                message=f"已达到今日下载上限 ({self.settings.daily_download_limit})，已自动中止以防风控。",
                            )
                        )
                        continue

                    if idx > 0:
                        delay = random.uniform(self.settings.min_delay_sec, self.settings.max_delay_sec)
                        await asyncio.sleep(delay)

                    target_pdf = self.settings.pdf_dir / build_safe_filename(paper)
                    oa_url = paper.oa_pdf_url
                    if not oa_url and paper.doi:
                        oa_url = await self.unpaywall.resolve_pdf_url(paper.doi, client)

                    downloaded_channel: Optional[str] = None
                    bridge_msg = ""
                    if oa_url and await self._download_pdf_http(oa_url, target_pdf, client):
                        downloaded_channel = "downloaded_oa"
                    elif req.allow_ustc_bridge and (paper.doi or oa_url):
                        ok, bridge_msg = await self.ustc_bridge.download_by_doi(paper.doi or oa_url or "", target_pdf)
                        if ok:
                            downloaded_channel = "downloaded_ustc_bridge"

                    if not downloaded_channel:
                        self.storage.log_download(paper.paper_id, "none", "failed")
                        results.append(
                            DownloadItemResult(
                                paper_id=paper.paper_id,
                                status="failed",
                                message=bridge_msg or "未找到可用 OA 全文；如需走校内 CARSI 权限，请先完成校内登录（完成后关闭登录窗口）并勾选「允许校内 CARSI 桥接」。",
                            )
                        )
                        continue

                    sha256 = hashlib.sha256(target_pdf.read_bytes()).hexdigest()
                    md_path = self.settings.md_dir / f"{target_pdf.stem}.md"
                    md_text = ""
                    try:
                        md_text = extract_pdf_to_markdown(target_pdf, md_path)
                    except Exception:
                        md_path = None

                    paper.local_pdf_path = str(target_pdf)
                    paper.local_md_path = str(md_path) if md_path else None
                    paper.sha256 = sha256
                    self.storage.upsert_paper(paper, fulltext=md_text)
                    self.storage.log_download(paper.paper_id, downloaded_channel, downloaded_channel)

                    results.append(
                        DownloadItemResult(
                            paper_id=paper.paper_id,
                            status=downloaded_channel,  # type: ignore[arg-type]
                            local_pdf_path=paper.local_pdf_path,
                            local_md_path=paper.local_md_path,
                            message=f"已保存到：{target_pdf}",
                        )
                    )

        return DownloadBatchResponse(
            results=results,
            today_download_count=self.storage.count_today_downloads(),
            daily_limit=self.settings.daily_download_limit,
        )
