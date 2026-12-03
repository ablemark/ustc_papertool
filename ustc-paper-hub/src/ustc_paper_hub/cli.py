"""Command-line entrypoint for USTC Paper Hub."""

from __future__ import annotations

import asyncio
import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from .api import create_app
from .config import Settings
from .downloader import USTCBridgeDownloader
from .models import SearchRequest
from .search import AggregatedSearcher
from .storage import LibraryStorage

app = typer.Typer(help="USTC Paper Hub: local paper search, download, and AI MCP bridge.")
console = Console()


@app.command()
def search(query: str, limit: int = 8) -> None:
    """Search papers across OpenAlex and arXiv and save metadata locally."""
    settings = Settings()
    settings.ensure_dirs()
    storage = LibraryStorage(settings.db_path)
    searcher = AggregatedSearcher(mailto=settings.unpaywall_email)

    res = asyncio.run(searcher.search(SearchRequest(query=query, limit=limit)))
    table = Table(title=f"Search Results ({res.total})")
    table.add_column("Paper ID", style="cyan", no_wrap=True)
    table.add_column("Year", style="magenta", width=6)
    table.add_column("Title", style="white")
    table.add_column("OA", style="green", width=4)

    for p in res.papers:
        storage.upsert_paper(p)
        table.add_row(p.paper_id, str(p.year or "-"), p.title[:70], "Yes" if p.oa_pdf_url else "No")
    console.print(table)


@app.command()
def serve(port: int = 8765) -> None:
    """Start local FastAPI server (127.0.0.1 only)."""
    settings = Settings(api_port=port)
    uvicorn.run(create_app(settings), host=settings.api_host, port=settings.api_port)


@app.command()
def mcp() -> None:
    """Start MCP Server over stdio for Claude Desktop / Cursor."""
    from .mcp_server import run_mcp_stdio

    run_mcp_stdio()


@app.command("auth-login")
def auth_login() -> None:
    """Open local Chromium to sign in to https://idp.ustc.edu.cn/ with your own account."""
    settings = Settings()
    USTCBridgeDownloader(settings).interactive_login()


@app.command()
def stats() -> None:
    """Show local library statistics and remaining daily download quota."""
    settings = Settings()
    settings.ensure_dirs()
    storage = LibraryStorage(settings.db_path)
    s = storage.get_stats(daily_limit=settings.daily_download_limit)
    console.print(s.model_dump())
