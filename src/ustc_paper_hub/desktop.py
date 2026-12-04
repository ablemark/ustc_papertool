"""Desktop entrypoint for packaged Windows .exe (starts local API + opens Web UI)."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from ustc_paper_hub.api import create_app
from ustc_paper_hub.config import Settings


def _ensure_safe_stdio(log_dir: Path) -> None:
    """In PyInstaller windowed (.exe, console=False) mode, sys.stdout/stderr may be None."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (log_dir / "app.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file


def configure_bundled_browsers() -> None:
    """Point Playwright to bundled Chromium folder if present next to the executable."""
    if os.getenv("PLAYWRIGHT_BROWSERS_PATH"):
        return
    candidates = [
        Path(sys.executable).resolve().parent / "playwright-browsers",
        Path(__file__).resolve().parents[2] / "playwright-browsers",
    ]
    for path in candidates:
        if path.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(path)
            return


def find_available_port(host: str, preferred_port: int) -> int:
    for port in (preferred_port, *range(preferred_port + 1, preferred_port + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex((host, port)) != 0:
                return port
    return preferred_port


def wait_for_server(host: str, port: int, timeout_sec: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def _run_server(host: str, port: int, settings: Settings) -> None:
    app = create_app(settings)
    # log_config=None avoids uvicorn calling sys.stderr.isatty() in console=False Windows .exe
    uvicorn.run(app, host=host, port=port, log_config=None)


def main() -> None:
    configure_bundled_browsers()

    # Support invoking MCP mode via `USTC-Paper-Hub.exe --mcp`
    if "--mcp" in sys.argv:
        from ustc_paper_hub.mcp_server import run_mcp_stdio

        run_mcp_stdio()
        return

    settings = Settings().load_persisted()
    _ensure_safe_stdio(settings.data_dir)

    # Support invoking USTC Shibboleth login via `USTC-Paper-Hub.exe --auth-login`
    if "--auth-login" in sys.argv:
        from ustc_paper_hub.downloader import USTCBridgeDownloader

        USTCBridgeDownloader(settings).interactive_login()
        return

    port = find_available_port(settings.api_host, settings.api_port)
    settings.api_port = port
    url = f"http://{settings.api_host}:{port}/"

    server_thread = threading.Thread(
        target=_run_server,
        args=(settings.api_host, port, settings),
        daemon=True,
    )
    server_thread.start()
    wait_for_server(settings.api_host, port, timeout_sec=10.0)

    try:
        import webview  # type: ignore[import-not-found]

        webview.create_window("USTC Paper Hub", url, width=1280, height=820, min_size=(960, 640))
        webview.start()
    except Exception:
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
