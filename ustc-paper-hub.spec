# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['src/ustc_paper_hub/desktop.py'],
    pathex=['src'],
    binaries=[],
    datas=[
        ('src/ustc_paper_hub/static/index.html', 'ustc_paper_hub/static'),
        ('src/ustc_paper_hub/static/reader.html', 'ustc_paper_hub/static'),
    ],
    hiddenimports=[
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'anyio._backends._asyncio',
        'ustc_paper_hub',
        'ustc_paper_hub.api',
        'ustc_paper_hub.config',
        'ustc_paper_hub.models',
        'ustc_paper_hub.storage',
        'ustc_paper_hub.search',
        'ustc_paper_hub.parser',
        'ustc_paper_hub.downloader',
        'ustc_paper_hub.adapters',
        'ustc_paper_hub.mcp_server',
        'pypdfium2',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'numpy', 'pandas', 'scipy', 'pytest', 'IPython'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='USTC-Paper-Hub',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='USTC-Paper-Hub',
)
