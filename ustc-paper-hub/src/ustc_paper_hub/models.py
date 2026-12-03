"""Data models for papers, search, downloads, and local library."""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class Paper(BaseModel):
    paper_id: str
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    title: str
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    venue: Optional[str] = None
    abstract: Optional[str] = None
    cited_by_count: int = 0
    oa_pdf_url: Optional[str] = None
    source: str = "openalex"
    local_pdf_path: Optional[str] = None
    local_md_path: Optional[str] = None
    sha256: Optional[str] = None


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Search keywords or DOI")
    year_from: Optional[int] = None
    year_to: Optional[int] = None
    limit: int = Field(default=10, ge=1, le=50)
    sources: list[Literal["openalex", "arxiv"]] = Field(default_factory=lambda: ["openalex", "arxiv"])


class SearchResponse(BaseModel):
    query: str
    total: int
    papers: list[Paper]


class DownloadRequest(BaseModel):
    paper_ids: list[str] = Field(..., min_length=1, description="List of paper_id or DOI strings")
    allow_ustc_bridge: bool = Field(
        default=False,
        description="If OA is unavailable, fall back to local USTC Shibboleth browser bridge.",
    )
    confirm_batch: bool = Field(
        default=False,
        description="Must be True when requesting more than batch_confirm_threshold papers at once.",
    )


class DownloadItemResult(BaseModel):
    paper_id: str
    status: Literal[
        "downloaded_oa",
        "downloaded_ustc_bridge",
        "already_exists",
        "needs_confirmation",
        "quota_exceeded",
        "not_found",
        "failed",
    ]
    local_pdf_path: Optional[str] = None
    local_md_path: Optional[str] = None
    message: str = ""


class DownloadBatchResponse(BaseModel):
    results: list[DownloadItemResult]
    today_download_count: int
    daily_limit: int


class LibraryStats(BaseModel):
    total_papers: int
    downloaded_pdfs: int
    parsed_markdowns: int
    today_downloads: int
    daily_limit: int
