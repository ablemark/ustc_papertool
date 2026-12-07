"""Application configuration, persistent local settings.json, and safety guardrails."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


def _default_data_dir() -> Path:
    docs = Path.home() / "Documents"
    if docs.exists():
        return docs / "USTC_Paper_Hub"
    return Path.home() / "USTC_Paper_Hub"


def _env_str(name: str, default: str) -> str:
    return os.getenv(f"USTC_PAPER_{name}", default)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(f"USTC_PAPER_{name}")
    return int(raw) if raw is not None else default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(f"USTC_PAPER_{name}")
    return float(raw) if raw is not None else default


PERSISTED_FIELDS = (
    "unpaywall_email",
    "daily_download_limit",
    "batch_confirm_threshold",
    "api_token",
    "custom_pdf_dir",
    "llm_base_url",
    "llm_api_key",
    "llm_model",
)


class Settings(BaseModel):
    data_dir: Path = Field(default_factory=lambda: Path(_env_str("DATA_DIR", str(_default_data_dir()))))
    custom_pdf_dir: str = Field(default_factory=lambda: _env_str("PDF_DIR", ""))
    unpaywall_email: str = Field(default_factory=lambda: _env_str("UNPAYWALL_EMAIL", "your_email@mail.ustc.edu.cn"))

    # Anti-abuse & rate-limiting guardrails
    min_delay_sec: float = Field(default_factory=lambda: _env_float("MIN_DELAY_SEC", 6.0))
    max_delay_sec: float = Field(default_factory=lambda: _env_float("MAX_DELAY_SEC", 15.0))
    daily_download_limit: int = Field(default_factory=lambda: _env_int("DAILY_DOWNLOAD_LIMIT", 50))
    batch_confirm_threshold: int = Field(default_factory=lambda: _env_int("BATCH_CONFIRM_THRESHOLD", 3))

    # Local-only REST API defaults
    api_host: str = Field(default_factory=lambda: _env_str("API_HOST", "127.0.0.1"))
    api_port: int = Field(default_factory=lambda: _env_int("API_PORT", 8765))
    api_token: str = Field(default_factory=lambda: _env_str("API_TOKEN", ""))

    # OpenAI-compatible LLM & translation API (DeepSeek / Qwen / Gemini / Ollama)
    llm_base_url: str = Field(default_factory=lambda: _env_str("LLM_BASE_URL", "https://api.deepseek.com/v1"))
    llm_api_key: str = Field(default_factory=lambda: _env_str("LLM_API_KEY", ""))
    llm_model: str = Field(default_factory=lambda: _env_str("LLM_MODEL", "deepseek-chat"))

    # USTC off-campus Shibboleth portal
    ustc_idp_portal_url: str = Field(default_factory=lambda: _env_str("USTC_IDP_PORTAL_URL", "https://idp.ustc.edu.cn/"))

    @property
    def settings_file(self) -> Path:
        return self.data_dir / "settings.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def pdf_dir(self) -> Path:
        if self.custom_pdf_dir.strip():
            return Path(self.custom_pdf_dir.strip()).expanduser()
        return self.data_dir / "pdfs"

    @property
    def md_dir(self) -> Path:
        return self.data_dir / "markdown"

    @property
    def notes_dir(self) -> Path:
        return self.data_dir / "notes"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser_profile"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.pdf_dir.mkdir(parents=True, exist_ok=True)
        self.md_dir.mkdir(parents=True, exist_ok=True)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)

    def load_persisted(self) -> "Settings":
        if not self.settings_file.exists():
            return self
        try:
            saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        except Exception:
            return self
        for key in PERSISTED_FIELDS:
            if key in saved and saved[key] is not None:
                setattr(self, key, saved[key])
        return self

    def save_persisted(self, updates: dict[str, Any]) -> None:
        self.ensure_dirs()
        for key in PERSISTED_FIELDS:
            if key in updates and updates[key] is not None:
                setattr(self, key, updates[key])
        self.ensure_dirs()
        payload = {k: getattr(self, k) for k in PERSISTED_FIELDS}
        self.settings_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def has_ustc_session(self) -> bool:
        return self.browser_profile_dir.exists() and any(self.browser_profile_dir.iterdir())
