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

from .api import create_app
from .config import Settings


def configure_bundled_browsers() -> None:
    """Point Playwright to bundled Chromium folder when running from installed/portable package."""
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


def _run_server(host: str, port: int, settings: Settings) -> None:
    app = create_app(settings)
    uvicorn.run(app, host=host, port=port, log_level="warning")


def main() -> None:
    configure_bundled_browsers()

    # Support invoking MCP mode via `USTC-Paper-Hub.exe --mcp`
    if "--mcp" in sys.argv:
        from .mcp_server import run_mcp_stdio

        run_mcp_stdio()
        return

    # Support invoking USTC Shibboleth login via `USTC-Paper-Hub.exe --auth-login`
    if "--auth-login" in sys.argv:
        from .downloader import USTCBridgeDownloader

        USTCBridgeDownloader(Settings()).interactive_login()
        return

    settings = Settings()
    port = find_available_port(settings.api_host, settings.api_port)
    settings.api_port = port
    url = f"http://{settings.api_host}:{port}/"

    server_thread = threading.Thread(
        target=_run_server,
        args=(settings.api_host, port, settings),
        daemon=True,
    )
    server_thread.start()
    time.sleep(0.8)

    try:
        import webview  # type: ignore[import-not-found]

        webview.create_window("USTC Paper Hub", url, width=1280, height=820, min_size=(960, 640))
        webview.start()
    except ImportError:
        print(f"USTC Paper Hub 已在本地启动：{url}")
        print("关闭此窗口即可退出服务。")
        webbrowser.open(url)
        try:
            while server_thread.is_alive():
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
