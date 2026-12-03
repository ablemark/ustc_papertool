#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "[首次运行 1/3] 创建独立虚拟环境..."
  python3 -m venv .venv
fi

if [ ! -f ".venv/.deps_installed" ]; then
  echo "[首次运行 2/3] 安装依赖..."
  .venv/bin/pip install -e ".[bridge]" -i https://pypi.tuna.tsinghua.edu.cn/simple || .venv/bin/pip install -e ".[bridge]"
  echo "[首次运行 3/3] 准备本地浏览器内核..."
  .venv/bin/playwright install chromium
  touch .venv/.deps_installed
fi

exec .venv/bin/python -m ustc_paper_hub.desktop
