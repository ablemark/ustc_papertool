"""Zero-config free academic translation helpers (all heavy Agent tasks route to WorkBuddy via MCP)."""

from __future__ import annotations

import httpx

from .config import Settings


async def translate_text(text: str, settings: Settings | None = None, target_lang: str = "中文") -> tuple[str, str]:
    """Zero-config free translation via MyMemory public endpoint."""
    clean = text.strip()
    if not clean:
        return "", "empty"
    langpair = "en|zh-CN" if ("中" in target_lang or target_lang.lower().startswith("zh")) else "zh-CN|en"
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            "https://api.mymemory.translated.net/get",
            params={"q": clean[:480], "langpair": langpair},
        )
        resp.raise_for_status()
        translated = (resp.json().get("responseData") or {}).get("translatedText") or ""
        return translated.strip(), "mymemory_free"


async def translate_page_bilingual(
    paragraphs: list[str],
    settings: Settings | None = None,
    paper_title: str = "",
) -> tuple[list[dict[str, str]], str]:
    """Translate page paragraphs into aligned English/Chinese pairs without requiring any API key."""
    if not paragraphs:
        return [], "empty"
    pairs: list[dict[str, str]] = []
    for p in paragraphs[:10]:
        zh, _ = await translate_text(p, settings, target_lang="中文")
        pairs.append({"en": p, "zh": zh})
    return pairs, "mymemory_free"
