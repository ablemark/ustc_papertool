"""Rate-limited OA-first downloader with local USTC Shibboleth browser bridge."""

from __future__ import annotations

import asyncio
import hashlib
import random
import re
from pathlib import Path
from typing import Optional

import httpx

from .adapters import detect_human_intervention, resolve_adapter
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
    Local-only Playwright persistent browser bridge.
    Reuses the user's own USTC Unified Identity (https://idp.ustc.edu.cn/) session stored locally,
    with dedicated adapters for IEEE, ACM, Nature, Elsevier, CNKI, and generic publishers.
    """

    def __init__(self, settings: Settings):
        self.settings = settings

    def interactive_login(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError(
                "未安装 playwright，请运行: pip install -e '.[bridge]' && playwright install chromium"
            ) from exc

        self.settings.ensure_dirs()
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(self.settings.browser_profile_dir),
                headless=False,
            )
            page = context.new_page()
            page.goto(self.settings.ustc_idp_portal_url, wait_until="domcontentloaded")
            print("请在弹出的浏览器中完成本人中科大统一身份认证，确认可正常访问目标数据库后关闭窗口。")
            page.wait_for_event("close", timeout=0)
            context.close()

    async def _wait_if_manual_needed(self, page, timeout_sec: int = 90) -> None:
        snippet = ""
        try:
            snippet = (await page.inner_text("body"))[:800]
        except Exception:
            pass
        reason = detect_human_intervention(page.url, snippet)
        if not reason:
            return
        print(f"[需要人工协助] {reason}（最多等待 {timeout_sec} 秒）")
        for _ in range(timeout_sec // 2):
            await asyncio.sleep(2)
            try:
                cur_text = (await page.inner_text("body"))[:800]
            except Exception:
                cur_text = ""
            if not detect_human_intervention(page.url, cur_text):
                return

    async def download_by_doi(self, doi: str, target_path: Path) -> bool:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return False

        self.settings.ensure_dirs()
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(
                user_data_dir=str(self.settings.browser_profile_dir),
                headless=False,
                accept_downloads=True,
            )
            try:
                page = await context.new_page()
                target_url = doi if doi.startswith("http") else f"https://doi.org/{doi}"
                await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                await self._wait_if_manual_needed(page)

                adapter = resolve_adapter(page.url)

                # Step 1: Try authenticated direct PDF URL transform (fast path for IEEE / ACM / Nature)
                direct_url = adapter.derive_pdf_url(page.url)
                if direct_url:
                    api_resp = await context.request.get(direct_url, timeout=30000)
                    if api_resp.ok:
                        body = await api_resp.body()
                        ctype = (api_resp.headers.get("content-type") or "").lower()
                        if "pdf" in ctype or body.startswith(b"%PDF"):
                            target_path.parent.mkdir(parents=True, exist_ok=True)
                            target_path.write_bytes(body)
                            return target_path.stat().st_size > 1024

                # Step 2: Fall back to publisher-specific PDF button selectors
                for selector in adapter.pdf_selectors:
                    locator = page.locator(selector).first
                    if await locator.count() > 0:
                        try:
                            async with page.expect_download(timeout=30000) as dl_info:
                                await locator.click()
                            download = await dl_info.value
                            await download.save_as(str(target_path))
                            if target_path.exists() and target_path.stat().st_size > 1024:
                                return True
                        except Exception:
                            await self._wait_if_manual_needed(page, timeout_sec=45)
                return False
            except Exception:
                return False
            finally:
                await context.close()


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
        if "pdf" not in content_type and not resp.content.startswith(b"%PDF"):
            return False
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(resp.content)
        return True

    async def download_batch(self, req: DownloadRequest) -> DownloadBatchResponse:
        self.settings.ensure_dirs()
        results: list[DownloadItemResult] = []

        # Human-in-the-loop guardrail for AI/batch requests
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
                headers={"User-Agent": "ustc-paper-hub/0.4.0 (local-academic-assistant)"},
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
                                message="本地已存在该 PDF。",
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
                    if oa_url and await self._download_pdf_http(oa_url, target_pdf, client):
                        downloaded_channel = "downloaded_oa"
                    elif req.allow_ustc_bridge and paper.doi:
                        ok = await self.ustc_bridge.download_by_doi(paper.doi, target_pdf)
                        if ok:
                            downloaded_channel = "downloaded_ustc_bridge"

                    if not downloaded_channel:
                        self.storage.log_download(paper.paper_id, "none", "failed")
                        results.append(
                            DownloadItemResult(
                                paper_id=paper.paper_id,
                                status="failed",
                                message="未找到可用 OA 全文；如需走校内 CARSI 权限，请先完成 auth-login 并开启 allow_ustc_bridge。",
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
                            message="下载并解析完成。",
                        )
                    )

        return DownloadBatchResponse(
            results=results,
            today_download_count=self.storage.count_today_downloads(),
            daily_limit=self.settings.daily_download_limit,
        )
