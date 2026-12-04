"""Local FastAPI REST service & Web UI (bound to 127.0.0.1 by default)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .config import Settings
from .downloader import DownloadManager
from .models import (
    DownloadBatchResponse,
    DownloadRequest,
    LibraryStats,
    Paper,
    SearchRequest,
    SearchResponse,
)
from .parser import paper_to_bibtex, read_markdown_pages
from .search import AggregatedSearcher
from .storage import LibraryStorage


class UserSettingsUpdate(BaseModel):
    unpaywall_email: Optional[str] = None
    daily_download_limit: Optional[int] = Field(default=None, ge=1, le=200)
    batch_confirm_threshold: Optional[int] = Field(default=None, ge=1, le=20)
    api_token: Optional[str] = None
    custom_pdf_dir: Optional[str] = None


def open_path_in_os(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def resolve_static_index() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "ustc_paper_hub" / "static" / "index.html"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "static" / "index.html"


def build_mcp_client_config(cfg: Settings) -> dict:
    if getattr(sys, "frozen", False):
        command = sys.executable
        args = ["--mcp"]
    else:
        command = sys.executable
        args = ["-m", "ustc_paper_hub.mcp_server"]
    return {
        "mcpServers": {
            "ustc-paper-hub": {
                "command": command,
                "args": args,
                "env": {
                    "USTC_PAPER_UNPAYWALL_EMAIL": cfg.unpaywall_email,
                },
            }
        }
    }


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    cfg = (settings or Settings()).load_persisted()
    cfg.ensure_dirs()
    storage = LibraryStorage(cfg.db_path)
    searcher = AggregatedSearcher(mailto=cfg.unpaywall_email)
    downloader = DownloadManager(cfg, storage)
    static_index = resolve_static_index()
    login_lock = threading.Lock()

    app = FastAPI(
        title="USTC Paper Hub Local API",
        version="1.1.0",
        description="Local-only paper search, OA/USTC Shibboleth download, Web UI, and AI tool API.",
    )

    def verify_token(authorization: Optional[str] = Header(default=None)) -> None:
        if not cfg.api_token:
            return
        if authorization != f"Bearer {cfg.api_token}":
            raise HTTPException(status_code=401, detail="Invalid or missing Bearer token")

    @app.get("/", include_in_schema=False)
    def serve_ui() -> FileResponse:
        if not static_index.exists():
            raise HTTPException(status_code=404, detail="Web UI asset missing")
        return FileResponse(static_index, media_type="text/html; charset=utf-8")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/settings", dependencies=[Depends(verify_token)])
    def get_settings() -> dict:
        return {
            "unpaywall_email": cfg.unpaywall_email,
            "daily_download_limit": cfg.daily_download_limit,
            "batch_confirm_threshold": cfg.batch_confirm_threshold,
            "custom_pdf_dir": cfg.custom_pdf_dir,
            "pdf_dir": str(cfg.pdf_dir),
            "has_api_token": bool(cfg.api_token),
            "has_ustc_session": cfg.has_ustc_session(),
            "data_dir": str(cfg.data_dir),
        }

    @app.post("/api/settings", dependencies=[Depends(verify_token)])
    def update_settings(payload: UserSettingsUpdate) -> dict:
        updates = payload.model_dump(exclude_none=True)
        cfg.save_persisted(updates)
        searcher.openalex.mailto = cfg.unpaywall_email
        downloader.unpaywall.email = cfg.unpaywall_email
        return {"status": "saved", "settings": get_settings()}

    @app.post("/api/open-folder", dependencies=[Depends(verify_token)])
    def open_download_folder() -> dict[str, str]:
        cfg.ensure_dirs()
        open_path_in_os(cfg.pdf_dir)
        return {"status": "opened", "path": str(cfg.pdf_dir)}

    @app.get("/api/mcp-config", dependencies=[Depends(verify_token)])
    def get_mcp_config() -> dict:
        return build_mcp_client_config(cfg)

    @app.post("/api/auth/login", dependencies=[Depends(verify_token)])
    def trigger_ustc_login() -> dict[str, str]:
        if login_lock.locked():
            return {"status": "running", "message": "校内登录窗口已打开，请完成登录后关闭该浏览器窗口再点下载。"}

        def _worker() -> None:
            with login_lock:
                try:
                    downloader.ustc_bridge.interactive_login()
                except Exception as exc:
                    print(f"[auth-login error] {exc}")

        threading.Thread(target=_worker, daemon=True).start()
        return {
            "status": "launched",
            "message": "已弹出本机 Edge 打开 idp.ustc.edu.cn，登录成功后请关闭该浏览器窗口再点下载。",
        }

    @app.post("/api/search", response_model=SearchResponse, dependencies=[Depends(verify_token)])
    async def search_papers(req: SearchRequest) -> SearchResponse:
        res = await searcher.search(req)
        for p in res.papers:
            storage.upsert_paper(p)
        return res

    @app.get("/api/papers", response_model=list[Paper], dependencies=[Depends(verify_token)])
    def list_papers(
        q: Optional[str] = Query(default=None, description="Optional FTS5 local query"),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> list[Paper]:
        if q:
            return storage.search_local(q, limit=limit)
        return storage.list_papers(limit=limit)

    @app.post("/api/papers/{paper_id:path}/open-pdf", dependencies=[Depends(verify_token)])
    def open_paper_pdf(paper_id: str) -> dict[str, str]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        open_path_in_os(Path(paper.local_pdf_path))
        return {"status": "opened", "path": paper.local_pdf_path}

    @app.get("/api/papers/{paper_id:path}/bibtex", dependencies=[Depends(verify_token)])
    def get_bibtex(paper_id: str) -> dict[str, str]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        return {"paper_id": paper.paper_id, "bibtex": paper_to_bibtex(paper)}

    @app.get("/api/papers/{paper_id:path}/markdown", dependencies=[Depends(verify_token)])
    def get_markdown(
        paper_id: str,
        start_page: int = Query(default=1, ge=1),
        end_page: int = Query(default=3, ge=1),
    ) -> dict[str, str]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_md_path or not Path(paper.local_md_path).exists():
            raise HTTPException(status_code=404, detail="Parsed markdown not available")
        content = read_markdown_pages(Path(paper.local_md_path), start_page=start_page, end_page=end_page)
        return {"paper_id": paper.paper_id, "content": content}

    @app.post("/api/download", response_model=DownloadBatchResponse, dependencies=[Depends(verify_token)])
    async def download_papers(req: DownloadRequest) -> DownloadBatchResponse:
        return await downloader.download_batch(req)

    @app.get("/api/stats", response_model=LibraryStats, dependencies=[Depends(verify_token)])
    def stats() -> LibraryStats:
        return storage.get_stats(daily_limit=cfg.daily_download_limit)

    return app
