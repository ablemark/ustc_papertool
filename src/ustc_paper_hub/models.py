"""Data models for papers, collections, notes, search, downloads, and local library."""

from typing import Literal, Optional
from pydantic import BaseModel, Field

ReadingStatus = Literal["unread", "reading", "read", "cited"]


class Collection(BaseModel):
    id: int
    name: str
    paper_count: int = 0
    created_at: str = ""


class CollectionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)


class Paper(BaseModel):
    paper_id: str
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    title: str
    authors: list[str] = Field(default_factory=list)
    year: Optional[int] = None
    venue: Optional[str] = None
    publisher: str = "Other"
    abstract: Optional[str] = None
    cited_by_count: int = 0
    oa_pdf_url: Optional[str] = None
    source: str = "openalex"
    sources_hit: list[str] = Field(default_factory=list)
    local_pdf_path: Optional[str] = None
    local_md_path: Optional[str] = None
    sha256: Optional[str] = None
    # v2.0 literature management fields
    reading_status: ReadingStatus = "unread"
    starred: bool = False
    tags: list[str] = Field(default_factory=list)
    collection_id: Optional[int] = None
    note_path: Optional[str] = None
    in_library: bool = False
    last_page: int = 1


class PaperUpdateRequest(BaseModel):
    title: Optional[str] = None
    authors: Optional[list[str]] = None
    year: Optional[int] = None
    venue: Optional[str] = None
    publisher: Optional[str] = None
    reading_status: Optional[ReadingStatus] = None
    starred: Optional[bool] = None
    tags: Optional[list[str]] = None
    collection_id: Optional[int] = None
    clear_collection: bool = False
    in_library: Optional[bool] = None
    last_page: Optional[int] = Field(default=None, ge=1)


class NoteUpdateRequest(BaseModel):
    content: str
    append: bool = False


SearchSource = Literal["openalex", "semantic_scholar", "crossref", "arxiv"]
SortOption = Literal["relevance", "citations", "year"]


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Search keywords, DOI, or arXiv ID")
    year_from: Optional[int] = None
    year_to: Optional[int] = None
    limit: int = Field(default=15, ge=1, le=50)
    sources: list[SearchSource] = Field(
        default_factory=lambda: ["openalex", "semantic_scholar", "crossref", "arxiv"]
    )
    sort_by: SortOption = "relevance"
    oa_only: bool = False
    publisher: Optional[str] = None


class SearchResponse(BaseModel):
    query: str
    total: int
    available_publishers: list[str] = Field(default_factory=list)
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


AnnotationKind = Literal["highlight", "box", "pin"]


class Annotation(BaseModel):
    id: int
    paper_id: str
    page_num: int = 1
    kind: AnnotationKind = "highlight"
    color: Literal["yellow", "green", "blue", "pink"] = "yellow"
    x: Optional[float] = None
    y: Optional[float] = None
    w: Optional[float] = None
    h: Optional[float] = None
    quote_text: str = ""
    comment: str = ""
    created_at: str = ""


class AnnotationCreate(BaseModel):
    page_num: int = Field(default=1, ge=1)
    kind: AnnotationKind = "highlight"
    color: Literal["yellow", "green", "blue", "pink"] = "yellow"
    x: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    y: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    w: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    h: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    quote_text: str = ""
    comment: str = ""


class AnnotationUpdate(BaseModel):
    color: Optional[Literal["yellow", "green", "blue", "pink"]] = None
    quote_text: Optional[str] = None
    comment: Optional[str] = None
    x: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    y: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    w: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    h: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class TranslateRequest(BaseModel):
    text: str = Field(..., min_length=1)
    target_lang: str = "中文"


class ExplainRequest(BaseModel):
    text: str = Field(..., min_length=1)
    paper_id: Optional[str] = None
    instruction: str = "请用清晰简洁的中文解释这段学术内容、核心结论或公式含义。"
