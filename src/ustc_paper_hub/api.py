"""Local FastAPI REST service & Closed-Loop Research Workstation API (127.0.0.1 only)."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
import io
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import unquote

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from .ai_service import translate_page_bilingual, translate_text
from .config import Settings
from .downloader import DownloadManager, build_safe_filename
from .models import (
    Annotation,
    AnnotationCreate,
    AnnotationUpdate,
    Collection,
    CollectionCreate,
    DownloadBatchResponse,
    DownloadRequest,
    LibraryStats,
    NoteUpdateRequest,
    Paper,
    PaperUpdateRequest,
    SearchRequest,
    SearchResponse,
    TranslateRequest,
)
from .parser import export_annotated_pdf, extract_glossary_offline, extract_page_paragraphs, extract_pdf_to_markdown, get_pdf_page_count, get_pdf_page_spans, get_pdf_page_text, locate_text_bbox_in_pdf, paper_to_bibtex, read_markdown_pages, render_pdf_page_png, search_pdf_text
from .search import AggregatedSearcher
from .storage import LibraryStorage
from .workbuddy import build_collection_handoff_prompt, build_workbuddy_task_prompt, install_mcp_to_workbuddy, launch_workbuddy


class CollectionHandoffRequest(BaseModel):
    collection_id: int
    task_type: str = "compare_matrix"


class WorkBuddyHandoffRequest(BaseModel):
    paper_id: str
    task_type: str = "annotate_page"
    page_num: int = Field(default=1, ge=1)
    selected_text: str = ""


class UserSettingsUpdate(BaseModel):
    unpaywall_email: Optional[str] = None
    daily_download_limit: Optional[int] = Field(default=None, ge=1, le=200)
    batch_confirm_threshold: Optional[int] = Field(default=None, ge=1, le=20)
    api_token: Optional[str] = None
    custom_pdf_dir: Optional[str] = None
    workbuddy_exe_path: Optional[str] = None


def open_path_in_os(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def resolve_static_file(filename: str) -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "ustc_paper_hub" / "static" / filename
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "static" / filename


def resolve_static_index() -> Path:
    return resolve_static_file("index.html")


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
        version="4.0.2",
        description="Local-only academic paper search, download, management, PDF reader, notes, and AI MCP bridge.",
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

    @app.get("/reader", include_in_schema=False)
    def serve_reader() -> FileResponse:
        reader_html = resolve_static_file("reader.html")
        if not reader_html.exists():
            raise HTTPException(status_code=404, detail="Reader UI asset missing")
        return FileResponse(reader_html, media_type="text/html; charset=utf-8")

    @app.get("/api/pdf/page-image", dependencies=[Depends(verify_token)])
    def get_pdf_page_image_query(
        paper_id: str = Query(...),
        page_num: int = Query(default=1, ge=1),
        zoom: float = Query(default=1.8, ge=0.5, le=3.0),
    ) -> Response:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        try:
            png_bytes = render_pdf_page_png(Path(paper.local_pdf_path), page_num=page_num, zoom=zoom)
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"PDF 渲染失败：{exc}") from exc
        return Response(content=png_bytes, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/pdf/page-text", dependencies=[Depends(verify_token)])
    def get_pdf_page_text_query(
        paper_id: str = Query(...),
        page_num: int = Query(default=1, ge=1),
    ) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        return {"page_num": page_num, "text": get_pdf_page_text(Path(paper.local_pdf_path), page_num)}

    @app.post("/api/papers/{paper_id:path}/attach-latest-download", dependencies=[Depends(verify_token)])
    def attach_latest_download(paper_id: str) -> Paper:
        """Bind the newest PDF downloaded in ~/Downloads to this paper, rename, and parse it."""
        paper = storage.get_paper(unquote(paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        downloads_dir = Path.home() / "Downloads"
        if not downloads_dir.exists():
            raise HTTPException(status_code=404, detail="未找到系统 Downloads 下载目录。")
        pdfs = sorted(downloads_dir.glob("*.pdf"), key=lambda f: f.stat().st_mtime, reverse=True)
        if not pdfs:
            raise HTTPException(status_code=404, detail="系统 Downloads 目录中没有找到 PDF 文件，请先在浏览器里点下载。")

        latest = pdfs[0]
        raw = latest.read_bytes()
        if not raw.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail=f"最新文件 {latest.name} 不是有效的 PDF。")

        cfg.ensure_dirs()
        target_pdf = cfg.pdf_dir / build_safe_filename(paper)
        shutil.copy2(latest, target_pdf)
        sha256 = hashlib.sha256(raw).hexdigest()
        md_path = cfg.md_dir / f"{target_pdf.stem}.md"
        md_text = ""
        try:
            md_text = extract_pdf_to_markdown(target_pdf, md_path)
        except Exception:
            md_path = None

        paper.local_pdf_path = str(target_pdf)
        paper.local_md_path = str(md_path) if md_path else None
        paper.sha256 = sha256
        paper.in_library = True
        storage.upsert_paper(paper, fulltext=md_text, in_library=True)
        return storage.get_paper(paper.paper_id) or paper

    @app.post("/api/ai/translate", dependencies=[Depends(verify_token)])
    async def api_translate(req: TranslateRequest) -> dict[str, str]:
        try:
            translated, engine = await translate_text(req.text, cfg, target_lang=req.target_lang)
            return {"translated": translated, "engine": engine}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"翻译失败：{exc}") from exc

    @app.get("/api/papers/{paper_id:path}/export-annotated-pdf", dependencies=[Depends(verify_token)])
    def api_export_annotated_pdf(paper_id: str) -> Response:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在。")
        anns = storage.list_annotations(paper.paper_id)
        pdf_bytes = export_annotated_pdf(Path(paper.local_pdf_path), anns)
        filename = f"{Path(paper.local_pdf_path).stem}_annotated.pdf"
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/pdf/page-spans", dependencies=[Depends(verify_token)])
    def get_pdf_page_spans_api(
        paper_id: str = Query(...),
        page_num: int = Query(default=1, ge=1),
    ) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        return {"page_num": page_num, "spans": get_pdf_page_spans(Path(paper.local_pdf_path), page_num)}

    @app.post("/api/papers/{paper_id:path}/annotate-quote", response_model=Annotation, dependencies=[Depends(verify_token)])
    def annotate_quote_on_pdf(paper_id: str, req: AnnotationCreate) -> Annotation:
        paper = storage.get_paper(unquote(paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        x, y, w, h, kind = req.x, req.y, req.w, req.h, req.kind
        if (x is None or y is None) and req.quote_text and paper.local_pdf_path and Path(paper.local_pdf_path).exists():
            bbox = locate_text_bbox_in_pdf(Path(paper.local_pdf_path), req.page_num, req.quote_text)
            if bbox:
                x, y, w, h = bbox
                kind = "box"
        ann = storage.create_annotation(
            paper.paper_id,
            AnnotationCreate(
                page_num=req.page_num,
                kind=kind,  # type: ignore[arg-type]
                color=req.color,
                x=x,
                y=y,
                w=w,
                h=h,
                quote_text=req.quote_text,
                comment=req.comment,
            ),
        )
        if not ann:
            raise HTTPException(status_code=500, detail="保存批注失败")
        return ann

    @app.post("/api/papers/{paper_id:path}/bilingual-page", dependencies=[Depends(verify_token)])
    async def api_bilingual_page(
        paper_id: str,
        page_num: int = Query(default=1, ge=1),
    ) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在。")
        paragraphs = extract_page_paragraphs(Path(paper.local_pdf_path), page_num)
        if not paragraphs:
            raise HTTPException(status_code=400, detail="当前页未提取到可翻译的文本段落。")
        try:
            pairs, engine = await translate_page_bilingual(paragraphs, cfg, paper_title=paper.title)
            return {"page_num": page_num, "engine": engine, "pairs": pairs}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"双语翻译失败：{exc}") from exc

    @app.post("/api/papers/{paper_id:path}/glossary", dependencies=[Depends(verify_token)])
    def api_paper_glossary(paper_id: str) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在。")
        items = extract_glossary_offline(Path(paper.local_pdf_path))
        return {"engine": "offline_regex", "items": items}

    @app.post("/api/workbuddy/install-mcp", dependencies=[Depends(verify_token)])
    def api_install_workbuddy_mcp() -> dict[str, object]:
        entry = build_mcp_client_config(cfg)["mcpServers"]["ustc-paper-hub"]
        try:
            return install_mcp_to_workbuddy(entry)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"写入 WorkBuddy 配置失败：{exc}") from exc

    @app.post("/api/workbuddy/handoff", dependencies=[Depends(verify_token)])
    def api_workbuddy_handoff(req: WorkBuddyHandoffRequest) -> dict[str, object]:
        paper = storage.get_paper(unquote(req.paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        prompt = build_workbuddy_task_prompt(
            paper,
            task_type=req.task_type,
            page_num=req.page_num,
            selected_text=req.selected_text,
        )
        launched, msg = launch_workbuddy(cfg.workbuddy_exe_path)
        return {"prompt": prompt, "launched": launched, "message": msg}

    @app.post("/api/workbuddy/handoff-collection", dependencies=[Depends(verify_token)])
    def api_workbuddy_handoff_collection(req: CollectionHandoffRequest) -> dict[str, object]:
        cols = {c.id: c for c in storage.list_collections()}
        col = cols.get(req.collection_id)
        if not col:
            raise HTTPException(status_code=404, detail="专题不存在")
        papers = storage.list_papers(limit=50, collection_id=req.collection_id, library_only=True)
        if not papers:
            raise HTTPException(status_code=400, detail="当前专题下暂无论文，请先添加论文后再交给 WorkBuddy。")
        prompt = build_collection_handoff_prompt(col.name, col.id, papers, task_type=req.task_type)
        launched, msg = launch_workbuddy(cfg.workbuddy_exe_path)
        return {"prompt": prompt, "launched": launched, "message": msg}

    @app.get("/api/papers/{paper_id:path}/citations", dependencies=[Depends(verify_token)])
    async def api_paper_citations(
        paper_id: str,
        direction: str = Query(default="references", pattern="^(references|cited_by)$"),
        limit: int = Query(default=15, ge=1, le=30),
    ) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.doi:
            raise HTTPException(status_code=400, detail="该论文缺少 DOI，无法查询 OpenAlex 引文关系。")
        async with httpx.AsyncClient(
            headers={"User-Agent": "ustc-paper-hub/4.0.0 (local-academic-assistant)"},
            follow_redirects=True,
        ) as client:
            items = await searcher.openalex.get_citations(paper.doi, direction=direction, client=client, limit=limit)
        for p in items:
            storage.upsert_paper(p, in_library=False)
        return {
            "source_title": paper.title,
            "direction": direction,
            "total": len(items),
            "papers": [p.model_dump() for p in items],
        }

    @app.get("/api/backup/export", dependencies=[Depends(verify_token)])
    def api_export_backup() -> Response:
        cfg.ensure_dirs()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if cfg.db_path.exists():
                zf.write(cfg.db_path, arcname="library.db")
            if cfg.settings_file.exists():
                zf.write(cfg.settings_file, arcname="settings.json")
            if cfg.notes_dir.exists():
                for nf in sorted(cfg.notes_dir.rglob("*.md")):
                    zf.write(nf, arcname=f"notes/{nf.relative_to(cfg.notes_dir).as_posix()}")
        stamp = datetime.now().strftime("%Y%m%d")
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="USTC-Paper-Hub-Backup-{stamp}.zip"'},
        )

    @app.post("/api/backup/restore", dependencies=[Depends(verify_token)])
    async def api_restore_backup(file: UploadFile = File(...)) -> dict[str, object]:
        cfg.ensure_dirs()
        raw = await file.read()
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail="请上传有效的备份 .zip 文件。") from exc

        restored_files = 0
        with zf:
            for member in zf.infolist():
                name = member.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/") or member.is_dir():
                    continue
                if name == "library.db":
                    cfg.db_path.write_bytes(zf.read(member))
                    storage._init_db()
                    restored_files += 1
                elif name == "settings.json":
                    cfg.settings_file.write_bytes(zf.read(member))
                    cfg.load_persisted()
                    restored_files += 1
                elif name.startswith("notes/") and name.endswith(".md"):
                    rel = name[len("notes/") :]
                    dest = cfg.notes_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(member))
                    restored_files += 1
        return {"status": "restored", "restored_files": restored_files}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # --- Settings & OS helpers ---
    @app.get("/api/settings", dependencies=[Depends(verify_token)])
    def get_settings() -> dict:
        return {
            "unpaywall_email": cfg.unpaywall_email,
            "daily_download_limit": cfg.daily_download_limit,
            "batch_confirm_threshold": cfg.batch_confirm_threshold,
            "custom_pdf_dir": cfg.custom_pdf_dir,
            "pdf_dir": str(cfg.pdf_dir),
            "notes_dir": str(cfg.notes_dir),
            "has_api_token": bool(cfg.api_token),
            "workbuddy_exe_path": cfg.workbuddy_exe_path,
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

    # --- Collections ---
    @app.get("/api/collections", response_model=list[Collection], dependencies=[Depends(verify_token)])
    def list_collections() -> list[Collection]:
        return storage.list_collections()

    @app.post("/api/collections", response_model=Collection, dependencies=[Depends(verify_token)])
    def create_collection(req: CollectionCreate) -> Collection:
        return storage.create_collection(req.name)

    @app.delete("/api/collections/{collection_id}", dependencies=[Depends(verify_token)])
    def delete_collection(collection_id: int) -> dict[str, str]:
        storage.delete_collection(collection_id)
        return {"status": "deleted"}

    # --- Search & Library ---
    @app.post("/api/search", response_model=SearchResponse, dependencies=[Depends(verify_token)])
    async def search_papers(req: SearchRequest) -> SearchResponse:
        res = await searcher.search(req)
        for p in res.papers:
            storage.upsert_paper(p, in_library=False)
        return res

    @app.get("/api/papers", response_model=list[Paper], dependencies=[Depends(verify_token)])
    def list_papers(
        q: Optional[str] = Query(default=None),
        collection_id: Optional[int] = Query(default=None),
        reading_status: Optional[str] = Query(default=None),
        starred: Optional[bool] = Query(default=None),
        tag: Optional[str] = Query(default=None),
        downloaded_only: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[Paper]:
        if q:
            return storage.search_local(q, limit=limit, library_only=True)
        return storage.list_papers(
            limit=limit,
            collection_id=collection_id,
            reading_status=reading_status,
            starred=starred,
            tag=tag,
            downloaded_only=downloaded_only,
            library_only=True,
        )

    @app.post("/api/library/scan-pdfs", dependencies=[Depends(verify_token)])
    def scan_local_pdf_folder() -> dict[str, int]:
        """Scan pdf_dir on disk and register any untracked PDF files into the in-app library."""
        cfg.ensure_dirs()
        existing_paths = {p.local_pdf_path for p in storage.list_papers(limit=1000, library_only=False) if p.local_pdf_path}
        added = 0
        for pdf_file in sorted(cfg.pdf_dir.glob("*.pdf")):
            if str(pdf_file) in existing_paths:
                continue
            raw = pdf_file.read_bytes()
            if not raw.startswith(b"%PDF"):
                continue
            sha = hashlib.sha256(raw).hexdigest()
            md_path = cfg.md_dir / f"{pdf_file.stem}.md"
            md_text = ""
            try:
                md_text = extract_pdf_to_markdown(pdf_file, md_path)
            except Exception:
                md_path = None
            paper = Paper(
                paper_id=f"local:{sha[:16]}",
                title=pdf_file.stem.replace("_", " ").strip(),
                publisher="Local PDF",
                source="folder_scan",
                local_pdf_path=str(pdf_file),
                local_md_path=str(md_path) if md_path else None,
                sha256=sha,
                in_library=True,
            )
            storage.upsert_paper(paper, fulltext=md_text, in_library=True)
            added += 1
        return {"added": added}

    @app.get("/api/papers/{paper_id:path}/detail", response_model=Paper, dependencies=[Depends(verify_token)])
    def get_paper_detail(paper_id: str) -> Paper:
        paper = storage.get_paper(unquote(paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        return paper

    @app.get("/api/papers/{paper_id:path}/annotations", response_model=list[Annotation], dependencies=[Depends(verify_token)])
    def get_annotations(paper_id: str) -> list[Annotation]:
        return storage.list_annotations(unquote(paper_id))

    @app.post("/api/papers/{paper_id:path}/annotations", response_model=Annotation, dependencies=[Depends(verify_token)])
    def add_annotation(paper_id: str, req: AnnotationCreate) -> Annotation:
        pid = unquote(paper_id)
        paper = storage.get_paper(pid)
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        x, y, w, h, kind = req.x, req.y, req.w, req.h, req.kind
        if (x is None or y is None) and req.quote_text.strip() and paper.local_pdf_path and Path(paper.local_pdf_path).exists():
            bbox = locate_text_bbox_in_pdf(Path(paper.local_pdf_path), req.page_num, req.quote_text)
            if bbox:
                x, y, w, h = bbox
                kind = "box"
        if x is None or y is None:
            existing_on_page = [a for a in storage.list_annotations(paper.paper_id) if a.page_num == req.page_num]
            x = 0.92
            y = round(min(0.88, 0.14 + len(existing_on_page) * 0.09), 4)
            kind = "pin"
        ann = storage.create_annotation(
            paper.paper_id,
            AnnotationCreate(
                page_num=req.page_num,
                kind=kind,  # type: ignore[arg-type]
                color=req.color,
                x=x,
                y=y,
                w=w,
                h=h,
                quote_text=req.quote_text,
                comment=req.comment,
            ),
        )
        if not ann:
            raise HTTPException(status_code=500, detail="保存批注失败")
        return ann

    @app.patch("/api/annotations/{ann_id}", response_model=Annotation, dependencies=[Depends(verify_token)])
    def patch_annotation(ann_id: int, req: AnnotationUpdate) -> Annotation:
        ann = storage.update_annotation(ann_id, req)
        if not ann:
            raise HTTPException(status_code=404, detail="Annotation not found")
        return ann

    @app.delete("/api/annotations/{ann_id}", dependencies=[Depends(verify_token)])
    def remove_annotation(ann_id: int) -> dict[str, str]:
        if not storage.delete_annotation(ann_id):
            raise HTTPException(status_code=404, detail="Annotation not found")
        return {"status": "deleted"}

    @app.post("/api/import/pdf", response_model=Paper, dependencies=[Depends(verify_token)])
    async def import_local_pdf(
        file: UploadFile = File(...),
        collection_id: Optional[int] = Form(default=None),
    ) -> Paper:
        cfg.ensure_dirs()
        raw = await file.read()
        if not raw or not raw.startswith(b"%PDF"):
            raise HTTPException(status_code=400, detail="请上传有效的 PDF 文件。")
        sha256 = hashlib.sha256(raw).hexdigest()
        orig_name = Path(file.filename or "imported.pdf").stem
        safe_stem = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", orig_name)[:80] or sha256[:12]
        pdf_path = cfg.pdf_dir / f"{safe_stem}.pdf"
        pdf_path.write_bytes(raw)

        md_path = cfg.md_dir / f"{safe_stem}.md"
        md_text = ""
        try:
            md_text = extract_pdf_to_markdown(pdf_path, md_path)
        except Exception:
            md_path = None

        paper = Paper(
            paper_id=f"local:{sha256[:16]}",
            title=orig_name.replace("_", " ").strip() or "Imported PDF",
            publisher="Local PDF",
            source="local_import",
            local_pdf_path=str(pdf_path),
            local_md_path=str(md_path) if md_path else None,
            sha256=sha256,
            collection_id=collection_id,
        )
        storage.upsert_paper(paper, fulltext=md_text, in_library=True)
        return storage.get_paper(paper.paper_id) or paper

    @app.get("/api/export/bibtex", response_class=PlainTextResponse, dependencies=[Depends(verify_token)])
    def export_collection_bibtex(collection_id: Optional[int] = Query(default=None)) -> str:
        papers = storage.list_papers(limit=500, collection_id=collection_id)
        return "\n".join(paper_to_bibtex(p) for p in papers)

    @app.patch("/api/papers/{paper_id:path}", response_model=Paper, dependencies=[Depends(verify_token)])
    def update_paper(paper_id: str, req: PaperUpdateRequest) -> Paper:
        updated = storage.update_paper_meta(unquote(paper_id), req)
        if not updated:
            raise HTTPException(status_code=404, detail="Paper not found")
        return updated

    @app.delete("/api/papers/{paper_id:path}", dependencies=[Depends(verify_token)])
    def delete_paper(paper_id: str) -> dict[str, str]:
        if not storage.delete_paper(unquote(paper_id)):
            raise HTTPException(status_code=404, detail="Paper not found")
        return {"status": "deleted"}

    @app.get("/api/papers/{paper_id:path}/pdf", dependencies=[Depends(verify_token)])
    def serve_paper_pdf(paper_id: str) -> FileResponse:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        return FileResponse(
            paper.local_pdf_path,
            media_type="application/pdf",
            headers={"Content-Disposition": "inline"},
        )

    @app.get("/api/papers/{paper_id:path}/pdf-info", dependencies=[Depends(verify_token)])
    def get_paper_pdf_info(paper_id: str) -> dict[str, int]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        return {"num_pages": get_pdf_page_count(Path(paper.local_pdf_path))}

    @app.get("/api/papers/{paper_id:path}/page/{page_num}/image", dependencies=[Depends(verify_token)])
    def get_paper_page_image(
        paper_id: str,
        page_num: int,
        zoom: float = Query(default=1.8, ge=0.5, le=3.0),
    ) -> Response:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        try:
            png_bytes = render_pdf_page_png(Path(paper.local_pdf_path), page_num=page_num, zoom=zoom)
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(content=png_bytes, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/papers/{paper_id:path}/page/{page_num}/text", dependencies=[Depends(verify_token)])
    def get_paper_page_text_api(paper_id: str, page_num: int) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        return {"page_num": page_num, "text": get_pdf_page_text(Path(paper.local_pdf_path), page_num)}

    @app.get("/api/papers/{paper_id:path}/pdf-search", dependencies=[Depends(verify_token)])
    def search_paper_pdf_api(
        paper_id: str,
        q: str = Query(..., min_length=1),
    ) -> dict[str, object]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        matches = search_pdf_text(Path(paper.local_pdf_path), q)
        return {
            "query": q,
            "total_pages": len(matches),
            "total_hits": sum(int(m["count"]) for m in matches),
            "matches": matches,
        }

    @app.post("/api/papers/{paper_id:path}/open-source", dependencies=[Depends(verify_token)])
    def open_paper_source_url(paper_id: str) -> dict[str, str]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        url = None
        if paper.doi:
            url = f"https://doi.org/{paper.doi}"
        elif paper.oa_pdf_url:
            url = paper.oa_pdf_url
        elif paper.arxiv_id:
            url = f"https://arxiv.org/abs/{paper.arxiv_id}"
        if not url:
            raise HTTPException(status_code=400, detail="该论文暂无可打开的 DOI 或原文链接。")
        webbrowser.open(url)
        return {"status": "opened", "url": url}

    @app.post("/api/papers/{paper_id:path}/open-pdf", dependencies=[Depends(verify_token)])
    def open_paper_pdf(paper_id: str) -> dict[str, str]:
        paper = storage.get_paper(unquote(paper_id))
        if not paper or not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            raise HTTPException(status_code=404, detail="本地 PDF 文件不存在，请先下载。")
        open_path_in_os(Path(paper.local_pdf_path))
        return {"status": "opened", "path": paper.local_pdf_path}

    @app.get("/api/papers/{paper_id:path}/note", dependencies=[Depends(verify_token)])
    def get_note(paper_id: str) -> dict[str, Optional[str]]:
        res = storage.get_note(unquote(paper_id))
        if res is None:
            raise HTTPException(status_code=404, detail="Paper not found")
        content, note_path = res
        return {"paper_id": unquote(paper_id), "content": content, "note_path": note_path}

    @app.put("/api/papers/{paper_id:path}/note", dependencies=[Depends(verify_token)])
    def save_note(paper_id: str, req: NoteUpdateRequest) -> dict[str, str]:
        res = storage.save_note(unquote(paper_id), req.content, cfg.notes_dir, append=req.append)
        if res is None:
            raise HTTPException(status_code=404, detail="Paper not found")
        content, note_path = res
        return {"status": "saved", "content": content, "note_path": note_path}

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
