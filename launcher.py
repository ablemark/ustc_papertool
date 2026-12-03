"""Zero-dependency bootstrapper for Windows/macOS/Linux one-click launch and .exe build."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MIRROR_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"


def run_cmd(cmd: list[str], check: bool = True) -> int:
    print(f"[CMD] {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if check and proc.returncode != 0:
        raise RuntimeError(f"命令执行失败 (exit={proc.returncode}): {' '.join(cmd)}")
    return proc.returncode


def venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def pip_install(py: Path, args: list[str], check: bool = True) -> int:
    rc = run_cmd([str(py), "-m", "pip", "install", *args, "-i", MIRROR_URL], check=False)
    if rc != 0:
        print("[提示] 镜像源安装失败，自动切换官方 PyPI 重试...")
        rc = run_cmd([str(py), "-m", "pip", "install", *args], check=check)
    return rc


def ensure_venv_and_deps(venv_dir: Path, for_build: bool = False) -> Path:
    py = venv_python(venv_dir)
    if not py.exists():
        print(f"[1/3] 正在创建独立虚拟环境: {venv_dir.name} ...")
        run_cmd([sys.executable, "-m", "venv", str(venv_dir)])

    marker = venv_dir / (".deps_build.ok" if for_build else ".deps_run.ok")
    if not marker.exists():
        print("[2/3] 正在安装核心依赖与 Playwright（优先使用国内镜像加速）...")
        pip_install(py, ["-e", ".[bridge]"], check=True)

        if for_build:
            pip_install(py, ["pyinstaller"], check=True)
            pip_install(py, ["pywebview"], check=False)
        else:
            # pywebview is optional; desktop.py falls back to system browser cleanly
            pip_install(py, ["pywebview"], check=False)
            print("[3/3] 正在下载本地 Chromium 浏览器内核（用于校内 CARSI 登录）...")
            rc_pw = run_cmd([str(py), "-m", "playwright", "install", "chromium"], check=False)
            if rc_pw != 0:
                print("[警告] Chromium 自动下载失败，不影响在线检索与 OA 下载；后续可手动运行 playwright install chromium。")

        marker.write_text("ok\n", encoding="utf-8")
    return py


def main() -> None:
    if sys.version_info < (3, 10):
        raise RuntimeError(f"需要 Python 3.10+，当前版本为 {sys.version.split()[0]}")

    build_exe = "--build-exe" in sys.argv
    if build_exe:
        print("============================================")
        print("  USTC Paper Hub - Windows EXE 一键打包")
        print("============================================")
        py = ensure_venv_and_deps(ROOT / ".venv-build", for_build=True)
        print("[打包] 正在运行 PyInstaller 生成 USTC-Paper-Hub.exe ...")
        run_cmd([str(py), "-m", "PyInstaller", "--clean", "--noconfirm", "ustc-paper-hub.spec"])
        exe_path = ROOT / "dist" / "USTC-Paper-Hub.exe"
        if exe_path.exists():
            print(f"\n[成功] 已生成独立程序: {exe_path}")
            if os.name == "nt":
                subprocess.Popen(["explorer", str(exe_path.parent)])
        else:
            raise RuntimeError("未找到 dist/USTC-Paper-Hub.exe，请检查上方日志。")
    else:
        print("============================================")
        print("  USTC Paper Hub - 零配置一键启动")
        print("============================================")
        py = ensure_venv_and_deps(ROOT / ".venv", for_build=False)
        print("[启动] 正在打开 USTC Paper Hub ...")
        run_cmd([str(py), "-m", "ustc_paper_hub.desktop"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\n[错误] {exc}")
        sys.exit(1)
