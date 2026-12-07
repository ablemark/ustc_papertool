"""Translation and academic AI assistant service (OpenAI-compatible API + free fallback)."""

from __future__ import annotations

import httpx

from .config import Settings


async def translate_text(text: str, settings: Settings, target_lang: str = "中文") -> tuple[str, str]:
    """Translate text using configured OpenAI-compatible LLM, falling back to MyMemory free API."""
    clean = text.strip()
    if not clean:
        return "", "empty"

    if settings.llm_api_key.strip():
        base = settings.llm_base_url.rstrip("/")
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{base}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.llm_api_key.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": settings.llm_model or "deepseek-chat",
                    "temperature": 0.2,
                    "messages": [
                        {
                            "role": "system",
                            "content": f"你是专业学术论文翻译助手。请将用户提供的学术段落准确、流畅地翻译成{target_lang}，保留专业术语与数学公式，不要添加多余寒暄。",
                        },
                        {"role": "user", "content": clean[:4000]},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            out = data["choices"][0]["message"]["content"].strip()
            return out, f"llm:{settings.llm_model}"

    # Free fallback (MyMemory API, no key required, chunked to 450 chars)
    langpair = "en|zh-CN" if "中" in target_lang or target_lang.lower().startswith("zh") else "zh-CN|en"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            "https://api.mymemory.translated.net/get",
            params={"q": clean[:480], "langpair": langpair},
        )
        resp.raise_for_status()
        translated = (resp.json().get("responseData") or {}).get("translatedText") or ""
        return translated.strip(), "mymemory_free"


async def explain_academic_text(
    text: str,
    settings: Settings,
    instruction: str = "请用清晰简洁的中文解释这段学术内容、核心结论或公式含义。",
    paper_title: str = "",
) -> str:
    if not settings.llm_api_key.strip():
        raise ValueError("尚未配置大模型 API Key，请先在首页右上角「设置」中填入 OpenAI 兼容 API（如 DeepSeek / Qwen / Gemini）。")

    base = settings.llm_base_url.rstrip("/")
    context_prefix = f"论文标题：{paper_title}\n\n" if paper_title else ""
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.llm_api_key.strip()}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.llm_model or "deepseek-chat",
                "temperature": 0.3,
                "messages": [
                    {"role": "system", "content": "你是严谨的科研精读助手，擅长公式推导、方法拆解和论文精读总结。"},
                    {"role": "user", "content": f"{context_prefix}{instruction}\n\n原文：\n{text[:4500]}"},
                ],
            },
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()


async def ai_generate_page_annotations(
    page_text: str,
    settings: Settings,
    paper_title: str = "",
    instruction: str = "请挑出本页最核心的 2 到 4 处关键句子、方法或公式，给出精准的英文原文摘录和简洁中文批注。",
) -> list[dict[str, str]]:
    """Ask the configured LLM to return structured PDF annotations (exact quote + Chinese comment + color)."""
    import json
    import re

    if not settings.llm_api_key.strip():
        raise ValueError("尚未配置大模型 API Key，请先在首页「设置」填入 DeepSeek / Qwen / Gemini / Ollama 的 OpenAI 兼容接口。")

    base = settings.llm_base_url.rstrip("/")
    sys_prompt = (
        "你是学术论文精读批注专家。请严格只输出一个 JSON 数组（不要 Markdown 代码块、不要多余解释），"
        "数组包含 2 到 4 个对象，每个对象必须包含字段："
        '{"quote": "必须是从原文逐字复制的连续短句(15到90字符，方便精确定位坐标)", '
        '"comment": "简洁犀利的中文批注(20到80字)", '
        '"color": "yellow|green|blue|pink 之一"}'
    )
    user_prompt = f"论文：{paper_title}\n要求：{instruction}\n\n本页原文：\n{page_text[:4500]}"

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{base}/chat/completions",
            headers={
                "Authorization": f"Bearer {settings.llm_api_key.strip()}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.llm_model or "deepseek-chat",
                "temperature": 0.2,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"].strip()

    # Extract JSON array even if wrapped in ```json ... ```
    m = re.search(r"\[[\s\S]*\]", raw)
    if not m:
        raise ValueError("大模型返回格式不是有效的 JSON 数组，请重试。")
    items = json.loads(m.group(0))
    cleaned: list[dict[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        quote = str(it.get("quote") or "").strip()
        comment = str(it.get("comment") or "").strip()
        color = str(it.get("color") or "yellow").strip().lower()
        if color not in ("yellow", "green", "blue", "pink"):
            color = "yellow"
        if quote or comment:
            cleaned.append({"quote": quote, "comment": comment, "color": color})
    return cleaned
