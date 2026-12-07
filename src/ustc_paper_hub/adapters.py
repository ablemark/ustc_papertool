"""Publisher-specific PDF extraction adapters for USTC Shibboleth/CARSI bridge."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse


@dataclass(frozen=True)
class PublisherAdapter:
    name: str
    domains: tuple[str, ...]
    pdf_selectors: tuple[str, ...]
    login_hint: str = ""

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == d or host.endswith(f".{d}") for d in self.domains)

    def derive_pdf_url(self, page_url: str) -> Optional[str]:
        """Optional fast-path URL transform from landing page URL to direct PDF URL."""
        return None


class IEEEAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="IEEE Xplore",
            domains=("ieeexplore.ieee.org",),
            pdf_selectors=(
                "a[href*='/stamp/stamp.jsp']",
                "a.xpl-btn-pdf",
                "a:has-text('PDF')",
            ),
            login_hint="若页面提示未登录，请点击 Institutional Sign In -> 选择 CARSI / University of Science and Technology of China。",
        )

    def derive_pdf_url(self, page_url: str) -> Optional[str]:
        m = re.search(r"/document/(\d+)", page_url)
        if m:
            return f"https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={m.group(1)}"
        return None


class ACMAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="ACM Digital Library",
            domains=("dl.acm.org",),
            pdf_selectors=(
                "a[href*='/doi/pdf/']",
                "a.btn--pdf",
                "a[title*='PDF' i]",
            ),
            login_hint="若页面未识别机构权限，请通过 https://idp.ustc.edu.cn/ 点击 ACM 入口刷新会话。",
        )

    def derive_pdf_url(self, page_url: str) -> Optional[str]:
        m = re.search(r"/doi/(?:abs/|full/)?(10\.\d{4,9}/[^\s?#]+)", page_url)
        if m:
            return f"https://dl.acm.org/doi/pdf/{m.group(1)}"
        return None


class NatureAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="Nature",
            domains=("nature.com",),
            pdf_selectors=(
                "a[data-track-action='download pdf']",
                "a[href$='.pdf']",
                "a:has-text('Download PDF')",
            ),
            login_hint="若页面提示订阅受限，请点击 Access through your institution 选择中科大 CARSI。",
        )

    def derive_pdf_url(self, page_url: str) -> Optional[str]:
        m = re.search(r"(https?://[^/]*nature\.com/articles/[A-Za-z0-9_-]+)", page_url)
        if m:
            return f"{m.group(1)}.pdf"
        return None


class ElsevierAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="Elsevier ScienceDirect",
            domains=("sciencedirect.com",),
            pdf_selectors=(
                "a.download-pdf-link",
                "li.ViewPDF a",
                "a[href*='/pdfft']",
                "a:has-text('View PDF')",
                "a:has-text('Download PDF')",
            ),
            login_hint="ScienceDirect 通常需要点击 Check access / Sign in via your institution 完成 CARSI 认证。",
        )


class CNKIAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="CNKI 中国知网",
            domains=("cnki.net", "kns.cnki.net", "chn.oversea.cnki.net"),
            pdf_selectors=(
                "#pdfDown",
                "a.btn-dlpdf",
                "a:has-text('PDF下载')",
                "a:has-text('整本下载')",
            ),
            login_hint="知网触发滑块验证或会话过期时，请在弹出的本机浏览器中手动完成验证。",
        )


class GenericPublisherAdapter(PublisherAdapter):
    def __init__(self) -> None:
        super().__init__(
            name="Generic Publisher",
            domains=(),
            pdf_selectors=(
                "a[href$='.pdf']",
                "a[href*='.pdf?']",
                "a[title*='PDF' i]",
                "a:has-text('Download PDF')",
                "a:has-text('PDF下载')",
                "button:has-text('Download PDF')",
            ),
        )


DEFAULT_ADAPTERS: tuple[PublisherAdapter, ...] = (
    IEEEAdapter(),
    ACMAdapter(),
    NatureAdapter(),
    ElsevierAdapter(),
    CNKIAdapter(),
)
GENERIC_ADAPTER = GenericPublisherAdapter()


def resolve_adapter(url: str) -> PublisherAdapter:
    for adapter in DEFAULT_ADAPTERS:
        if adapter.matches(url):
            return adapter
    return GENERIC_ADAPTER


def detect_human_intervention(url: str, page_text: str = "") -> Optional[str]:
    """Detect USTC Shibboleth login prompts or publisher CAPTCHAs that require manual action."""
    low_url = url.lower()
    low_text = page_text.lower()
    if "id.ustc.edu.cn" in low_url or "idp.ustc.edu.cn" in low_url or "carsi" in low_url:
        return "检测到中科大统一身份认证/CARSI 跳转，请在弹出的浏览器中手动完成登录。"
    captcha_markers = ("captcha", "verify you are human", "cloudflare", "滑块", "安全验证", "拼图验证")
    if any(m in low_url or m in low_text for m in captcha_markers):
        return "检测到出版商或知网人机验证，请在弹出的浏览器中手动完成验证。"
    return None


STRICT_WAF_DOMAINS: tuple[str, ...] = (
    "opticsjournal.net",
    "researchgate.net",
)


def is_strict_waf_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in STRICT_WAF_DOMAINS)
