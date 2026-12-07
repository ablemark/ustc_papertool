"""WorkBuddy desktop integration: 1-click ~/.workbuddy/mcp.json + SKILL.md installer, launcher, and task handoff."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .models import Paper

WORKBUDDY_SKILL_MD = """---
name: ustc-paper-research
description: 使用本地 ustc-paper-hub MCP 工具执行学术论文检索、OA/校内权限下载、PDF 精准坐标高亮批注、笔记读写、引文滚雪球与多论文综述对比。
---

# USTC 科研文献闭环助手技能

当用户提到查论文、精读 PDF、在 PDF 上做批注、整理研究专题、做组会汇报或写文献综述时，按以下标准流程调用 `ustc-paper-hub` MCP 工具：

## 1. 检索与引文滚雪球
- 优先调用 `search_papers(query, year_from, sort_by, oa_only, publisher, limit)` 聚合检索英文文献（OpenAlex + Semantic Scholar + CrossRef + arXiv）。
- 找到关键论文后，可用 `get_paper_citations(paper_id, direction="references"|"cited_by")` 顺藤摸瓜展开奠基工作与最新改进。
- 如需下载全文，调用 `download_papers(paper_ids, allow_ustc_bridge=False)`；一次超过 3 篇前务必先向用户确认清单。

## 2. PDF 精读与直接画框批注
- 先调用 `read_paper_content(paper_id, start_page, end_page)` 按页读取正文，节省上下文。
- 需要直接在 PDF 上标重点时，调用 `annotate_pdf_by_quote(paper_id, page_num, quote_text, comment, color)`：
  - `quote_text` 必须是原文连续短句（15–80 字符），后端会自动计算精确坐标画彩色高亮框；
  - 用户的精读页会在 3 秒内自动同步显示你的批注。
- 批注完成后，如用户需要在系统 PDF 阅读器中查看，调用 `sync_annotations_to_pdf(paper_id)` 生成同目录 `*_annotated.pdf`。

## 3. 精读笔记与专题综述
- 调用 `save_paper_note(paper_id, content, append=True)` 将精读总结、审稿漏洞分析或 PyTorch 复现骨架写入本地 `notes/*.md`。
- 做多论文对比或组会汇报时，先调用 `list_collections()` / `search_local_library()` 获取专题论文，逐篇读取摘要/正文/笔记后输出结构化对比表，并用 `export_bibtex(collection_id=...)` 附带标准引用。
"""


def default_workbuddy_mcp_path() -> Path:
    return Path.home() / ".workbuddy" / "mcp.json"


def default_workbuddy_skill_path() -> Path:
    return Path.home() / ".workbuddy" / "skills" / "ustc-paper-research" / "SKILL.md"


def install_mcp_to_workbuddy(
    mcp_entry: dict,
    target_path: Optional[Path] = None,
    skill_path: Optional[Path] = None,
) -> dict[str, object]:
    """
    Safely merge ustc-paper-hub into ~/.workbuddy/mcp.json (preserving existing MCP servers)
    and install the companion research SKILL.md into ~/.workbuddy/skills/ustc-paper-research/SKILL.md.
    """
    cfg_path = target_path or default_workbuddy_mcp_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)

    existing: dict = {}
    if cfg_path.exists():
        try:
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                existing = parsed
        except Exception:
            existing = {}

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers["ustc-paper-hub"] = mcp_entry
    existing["mcpServers"] = servers
    cfg_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    sk_path = skill_path or default_workbuddy_skill_path()
    sk_path.parent.mkdir(parents=True, exist_ok=True)
    sk_path.write_text(WORKBUDDY_SKILL_MD, encoding="utf-8")

    return {
        "status": "installed",
        "path": str(cfg_path),
        "skill_path": str(sk_path),
        "server_count": len(servers),
    }


def find_workbuddy_exe(configured_path: str = "") -> Optional[Path]:
    if configured_path.strip():
        cand = Path(configured_path.strip().strip('"')).expanduser()
        if cand.exists():
            return cand

    which_wb = shutil.which("workbuddy") or shutil.which("WorkBuddy")
    if which_wb:
        return Path(which_wb)

    local_app = os.getenv("LOCALAPPDATA", "")
    prog_files = os.getenv("ProgramFiles", r"C:\Program Files")
    prog_x86 = os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")

    candidates = [
        Path(local_app) / "Programs" / "WorkBuddy" / "WorkBuddy.exe" if local_app else None,
        Path(local_app) / "WorkBuddy" / "WorkBuddy.exe" if local_app else None,
        Path(prog_files) / "WorkBuddy" / "WorkBuddy.exe",
        Path(prog_x86) / "WorkBuddy" / "WorkBuddy.exe",
    ]
    for c in candidates:
        if c and c.exists():
            return c
    return None


def launch_workbuddy(configured_path: str = "") -> tuple[bool, str]:
    exe = find_workbuddy_exe(configured_path)
    if not exe:
        return (
            False,
            "任务指令已复制到剪贴板！未自动探测到 WorkBuddy.exe，请手动切到 WorkBuddy 按 Ctrl+V 回车（也可在「设置」填入路径自动拉起）。",
        )
    try:
        if os.name == "nt":
            os.startfile(str(exe))  # type: ignore[attr-defined]
        else:
            subprocess.Popen([str(exe)])
        return True, f"已自动复制任务指令并唤起 WorkBuddy（{exe.name}），直接 Ctrl+V 回车即可执行！"
    except Exception as exc:
        return False, f"任务指令已复制到剪贴板，但拉起 WorkBuddy 失败（{exc}），请手动切换窗口 Ctrl+V。"


def build_workbuddy_task_prompt(
    paper: Paper,
    task_type: str = "annotate_page",
    page_num: int = 1,
    selected_text: str = "",
) -> str:
    header = (
        f"请使用 `ustc-paper-research` 技能和 `ustc-paper-hub` MCP 处理以下论文：\n"
        f"- 论文：{paper.title}\n"
        f"- paper_id：`{paper.paper_id}`\n"
        f"- 当前页：第 {page_num} 页\n"
    )
    if selected_text.strip():
        header += f"- 选中原文：\n> {selected_text.strip()[:1200]}\n"

    if task_type == "explain_selection":
        body = (
            f"\n请结合上下文深度解释选中内容，调用 `annotate_pdf_by_quote` 在第 {page_num} 页原 PDF 上画蓝色高亮并写中文批注，"
            f"最后调用 `save_paper_note(..., append=True)` 追加进精读笔记。"
        )
    elif task_type == "review_and_gaps":
        body = (
            "\n请化身严苛审稿人（Reviewer #2），通读关键章节后指出 3 个隐含假设/实验漏洞，并提出 3 个可发表新工作的 Research Gap，"
            "最后调用 `save_paper_note(..., append=True)` 保存到笔记。"
        )
    elif task_type == "code_from_paper":
        body = (
            f"\n请读取第 {page_num} 页核心公式或方法，严格沿用论文符号写出带 Tensor 维度注释的可运行 PyTorch 骨架代码，"
            "并调用 `save_paper_note(..., append=True)` 保存到笔记。"
        )
    else:
        body = (
            f"\n请调用 `read_paper_content` 阅读第 {page_num} 页全文，挑出最核心的 3 处结论或公式，"
            f"逐一调用 `annotate_pdf_by_quote` 直接在原 PDF 上画高亮框并写中文批注。"
        )
    return header + body


def build_collection_handoff_prompt(
    collection_name: str,
    collection_id: int,
    papers: list[Paper],
    task_type: str = "compare_matrix",
) -> str:
    listing = "\n".join(
        f"  {i+1}. {p.title} ({p.year or '-'}, {p.publisher}) — `paper_id`: `{p.paper_id}`"
        for i, p in enumerate(papers[:20])
    )
    header = (
        f"请使用 `ustc-paper-research` 技能和 `ustc-paper-hub` MCP 综合分析研究专题「{collection_name}」(collection_id={collection_id}) 中的以下 {len(papers[:20])} 篇论文：\n"
        f"{listing}\n"
    )
    if task_type == "group_meeting":
        body = (
            "\n任务：请读取这些论文的摘要、笔记与关键页内容，为我生成一份**组会汇报 PPT 大纲**（包含：研究背景与痛点、核心方法路线对比、关键实验结果汇总、以及我下一步可以尝试的 2–3 个实验方向），并附带 `export_bibtex` 引用清单。"
        )
    elif task_type == "evolution_map":
        body = (
            "\n任务：请按时间顺序梳理这批论文的**技术演进脉络**（每篇解决了前人的什么问题、引入了什么新局限），总结该子领域目前尚未解决的开放问题。"
        )
    else:
        body = (
            "\n任务：请读取这批论文的核心内容，生成一张**结构化多论文对比矩阵表**（列包含：论文/年份、核心问题、核心方法、数据集、最强指标、主要局限性），并附带可直接放进 LaTeX 的对比表格代码与 BibTeX。"
        )
    return header + body
