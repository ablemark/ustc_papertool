"""Upgraded 4-engine English academic search (OpenAlex + Semantic Scholar + CrossRef + arXiv)."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
import xml.etree.ElementTree as ET
from typing import Optional

import httpx

from .models import Paper, SearchRequest, SearchResponse

DOI_PREFIX_PUBLISHERS: dict[str, str] = {
    "10.1109/": "IEEE Xplore",
    "10.1145/": "ACM DL",
    "10.1038/": "Nature",
    "10.1016/": "Elsevier",
    "10.1007/": "Springer",
    "10.1186/": "Springer",
    "10.1021/": "ACS",
    "10.1002/": "Wiley",
    "10.1111/": "Wiley",
    "10.1103/": "APS",
    "10.1126/": "Science",
    "10.1093/": "Oxford",
    "10.1017/": "Cambridge",
    "10.1080/": "Taylor & Francis",
    "10.1063/": "AIP",
    "10.1088/": "IOP",
    "10.1039/": "RSC",
    "10.1073/": "PNAS",
    "10.1371/": "PLOS",
    "10.3389/": "Frontiers",
    "10.3390/": "MDPI",
    "10.48550/": "arXiv",
}

DOI_REGEX = re.compile(r"(10\.\d{4,9}/[^\s\"'<>]+)", re.IGNORECASE)
ARXIV_REGEX = re.compile(r"^(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)$", re.IGNORECASE)


def normalize_doi(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = raw.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    cleaned = cleaned.rstrip(".,;)")
    return cleaned or None


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())


def detect_publisher(
    doi: Optional[str] = None,
    arxiv_id: Optional[str] = None,
    venue: Optional[str] = None,
    oa_url: Optional[str] = None,
    raw_publisher: Optional[str] = None,
) -> str:
    if doi:
        low_doi = doi.lower()
        for prefix, name in DOI_PREFIX_PUBLISHERS.items():
            if low_doi.startswith(prefix):
                return name
    if arxiv_id or (oa_url and "arxiv.org" in oa_url.lower()):
        return "arXiv"
    hint = f"{raw_publisher or ''} {venue or ''} {oa_url or ''}".lower()
    keyword_map = (
        ("ieee", "IEEE Xplore"),
        ("acm", "ACM DL"),
        ("nature", "Nature"),
        ("elsevier", "Elsevier"),
        ("sciencedirect", "Elsevier"),
        ("springer", "Springer"),
        ("american chemical society", "ACS"),
        ("wiley", "Wiley"),
        ("american physical society", "APS"),
        ("aaas", "Science"),
        ("arxiv", "arXiv"),
        ("pubmed", "PubMed"),
        ("pmc", "PubMed"),
    )
    for kw, name in keyword_map:
        if kw in hint:
            return name
    if raw_publisher and raw_publisher.strip():
        return raw_publisher.strip()[:28]
    return "Other"


def reconstruct_openalex_abstract(inverted_index: Optional[dict[str, list[int]]]) -> Optional[str]:
    if not inverted_index:
        return None
    positions: dict[int, str] = {}
    for word, idxs in inverted_index.items():
        for idx in idxs:
            positions[idx] = word
    if not positions:
        return None
    return " ".join(positions[i] for i in sorted(positions))


def make_paper_id(doi: Optional[str], arxiv_id: Optional[str], title: str) -> str:
    if doi:
        return f"doi:{doi}"
    if arxiv_id:
        return f"arxiv:{arxiv_id}"
    digest = hashlib.sha1(normalize_title(title).encode("utf-8")).hexdigest()[:12]
    return f"title:{digest}"


def strip_html_tags(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    cleaned = re.sub(r"<[^>]+>", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or None


class OpenAlexClient:
    BASE_URL = "https://api.openalex.org/works"

    def __init__(self, mailto: str = ""):
        self.mailto = mailto

    def _parse_item(self, item: dict) -> Optional[Paper]:
        title = (item.get("display_name") or "").strip()
        if not title:
            return None
        doi = normalize_doi(item.get("doi"))
        authors = [
            a["author"]["display_name"]
            for a in item.get("authorships", [])
            if a.get("author", {}).get("display_name")
        ]
        primary_loc = item.get("primary_location") or {}
        source_obj = primary_loc.get("source") or {}
        venue = source_obj.get("display_name")
        raw_pub = source_obj.get("host_organization_name")
        best_oa = item.get("best_oa_location") or {}
        oa_pdf = best_oa.get("pdf_url") or (item.get("open_access") or {}).get("oa_url")
        abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index"))
        publisher = detect_publisher(doi=doi, venue=venue, oa_url=oa_pdf, raw_publisher=raw_pub)

        return Paper(
            paper_id=make_paper_id(doi, None, title),
            doi=doi,
            title=title,
            authors=authors,
            year=item.get("publication_year"),
            venue=venue,
            publisher=publisher,
            abstract=abstract,
            cited_by_count=int(item.get("cited_by_count") or 0),
            oa_pdf_url=oa_pdf,
            source="openalex",
            sources_hit=["openalex"],
        )

    async def lookup_doi(self, doi: str, client: httpx.AsyncClient) -> list[Paper]:
        params = {"mailto": self.mailto} if self.mailto and "@" in self.mailto else {}
        resp = await client.get(f"{self.BASE_URL}/https://doi.org/{doi}", params=params, timeout=15.0)
        if resp.status_code != 200:
            return []
        paper = self._parse_item(resp.json())
        return [paper] if paper else []

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params: dict[str, str | int] = {
            "search": req.query,
            "per-page": min(req.limit * 2, 50),
        }
        filters: list[str] = []
        if req.year_from:
            filters.append(f"from_publication_date:{req.year_from}-01-01")
        if req.year_to:
            filters.append(f"to_publication_date:{req.year_to}-12-31")
        if req.oa_only:
            filters.append("is_oa:true")
        if filters:
            params["filter"] = ",".join(filters)
        if req.sort_by == "citations":
            params["sort"] = "cited_by_count:desc"
        elif req.sort_by == "year":
            params["sort"] = "publication_date:desc"
        if self.mailto and "@" in self.mailto:
            params["mailto"] = self.mailto

        resp = await client.get(self.BASE_URL, params=params, timeout=18.0)
        resp.raise_for_status()
        papers: list[Paper] = []
        for item in resp.json().get("results", []):
            p = self._parse_item(item)
            if p:
                papers.append(p)
        return papers



    async def get_citations(
        self, doi: str, direction: str, client: httpx.AsyncClient, limit: int = 15
    ) -> list[Paper]:
        """Snowball upstream references or downstream citing works via free OpenAlex API."""
        norm = normalize_doi(doi)
        if not norm:
            return []
        base_params = {"mailto": self.mailto} if self.mailto and "@" in self.mailto else {}
        resp = await client.get(f"{self.BASE_URL}/https://doi.org/{norm}", params=base_params, timeout=18.0)
        if resp.status_code != 200:
            return []
        work = resp.json()
        work_id = (work.get("id") or "").rsplit("/", 1)[-1]
        if not work_id:
            return []

        if direction == "cited_by":
            params = {
                **base_params,
                "filter": f"cites:{work_id}",
                "sort": "cited_by_count:desc",
                "per-page": min(limit, 30),
            }
            r2 = await client.get(self.BASE_URL, params=params, timeout=18.0)
            if r2.status_code != 200:
                return []
            return [p for item in r2.json().get("results", []) if (p := self._parse_item(item))]

        # Upstream references
        refs = [u.rsplit("/", 1)[-1] for u in (work.get("referenced_works") or [])[: min(limit, 25)]]
        if not refs:
            return []
        params = {
            **base_params,
            "filter": f"openalex_id:{'|'.join(refs)}",
            "sort": "cited_by_count:desc",
            "per-page": len(refs),
        }
        r2 = await client.get(self.BASE_URL, params=params, timeout=18.0)
        if r2.status_code != 200:
            return []
        return [p for item in r2.json().get("results", []) if (p := self._parse_item(item))]


class SemanticScholarClient:
    BASE_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
    FIELDS = "title,authors,year,venue,abstract,citationCount,externalIds,openAccessPdf"

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params: dict[str, str | int] = {
            "query": req.query,
            "limit": min(req.limit * 2, 40),
            "fields": self.FIELDS,
        }
        if req.year_from and req.year_to:
            params["year"] = f"{req.year_from}-{req.year_to}"
        elif req.year_from:
            params["year"] = f"{req.year_from}-"
        elif req.year_to:
            params["year"] = f"-{req.year_to}"
        if req.oa_only:
            params["openAccessPdf"] = ""

        resp = await client.get(self.BASE_URL, params=params, timeout=15.0)
        if resp.status_code != 200:
            return []

        papers: list[Paper] = []
        for item in resp.json().get("data", []):
            title = (item.get("title") or "").strip()
            if not title:
                continue
            ext = item.get("externalIds") or {}
            doi = normalize_doi(ext.get("DOI"))
            arxiv_id = ext.get("ArXiv")
            oa_pdf = (item.get("openAccessPdf") or {}).get("url")
            if not oa_pdf and arxiv_id:
                oa_pdf = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
            venue = (item.get("venue") or "").strip() or None
            authors = [a["name"] for a in item.get("authors", []) if a.get("name")]
            publisher = detect_publisher(doi=doi, arxiv_id=arxiv_id, venue=venue, oa_url=oa_pdf)

            papers.append(
                Paper(
                    paper_id=make_paper_id(doi, arxiv_id, title),
                    doi=doi,
                    arxiv_id=arxiv_id,
                    title=title,
                    authors=authors,
                    year=item.get("year"),
                    venue=venue,
                    publisher=publisher,
                    abstract=(item.get("abstract") or "").strip() or None,
                    cited_by_count=int(item.get("citationCount") or 0),
                    oa_pdf_url=oa_pdf,
                    source="semantic_scholar",
                    sources_hit=["semantic_scholar"],
                )
            )
        return papers


class CrossRefClient:
    BASE_URL = "https://api.crossref.org/works"

    def __init__(self, mailto: str = ""):
        self.mailto = mailto

    def _parse_item(self, item: dict) -> Optional[Paper]:
        titles = item.get("title") or []
        title = (titles[0] if titles else "").strip()
        if not title:
            return None
        doi = normalize_doi(item.get("DOI"))
        authors = []
        for a in item.get("author", []):
            full = f"{a.get('given', '')} {a.get('family', '')}".strip()
            if full:
                authors.append(full)
        year = None
        for key in ("published-print", "published-online", "issued", "created"):
            parts = (item.get(key) or {}).get("date-parts") or []
            if parts and parts[0] and isinstance(parts[0][0], int):
                year = parts[0][0]
                break
        containers = item.get("container-title") or []
        venue = (containers[0] if containers else "").strip() or None
        raw_pub = (item.get("publisher") or "").strip() or None
        abstract = strip_html_tags(item.get("abstract"))
        publisher = detect_publisher(doi=doi, venue=venue, raw_publisher=raw_pub)

        return Paper(
            paper_id=make_paper_id(doi, None, title),
            doi=doi,
            title=title,
            authors=authors,
            year=year,
            venue=venue,
            publisher=publisher,
            abstract=abstract,
            cited_by_count=int(item.get("is-referenced-by-count") or 0),
            oa_pdf_url=None,
            source="crossref",
            sources_hit=["crossref"],
        )

    async def lookup_doi(self, doi: str, client: httpx.AsyncClient) -> list[Paper]:
        resp = await client.get(f"{self.BASE_URL}/{doi}", timeout=15.0)
        if resp.status_code != 200:
            return []
        paper = self._parse_item(resp.json().get("message") or {})
        return [paper] if paper else []

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params: dict[str, str | int] = {
            "query.bibliographic": req.query,
            "rows": min(req.limit * 2, 30),
        }
        filters: list[str] = []
        if req.year_from:
            filters.append(f"from-pub-date:{req.year_from}")
        if req.year_to:
            filters.append(f"until-pub-date:{req.year_to}")
        if filters:
            params["filter"] = ",".join(filters)
        if self.mailto and "@" in self.mailto:
            params["mailto"] = self.mailto

        resp = await client.get(self.BASE_URL, params=params, timeout=18.0)
        if resp.status_code != 200:
            return []

        papers: list[Paper] = []
        for item in (resp.json().get("message") or {}).get("items", []):
            p = self._parse_item(item)
            if p:
                papers.append(p)
        return papers


class ArxivClient:
    BASE_URL = "https://export.arxiv.org/api/query"
    NS = {"atom": "http://www.w3.org/2005/Atom"}

    def _parse_feed(self, xml_text: str, req: Optional[SearchRequest] = None) -> list[Paper]:
        root = ET.fromstring(xml_text)
        papers: list[Paper] = []
        for entry in root.findall("atom:entry", self.NS):
            title = " ".join((entry.findtext("atom:title", "", self.NS) or "").split())
            if not title:
                continue
            raw_id = (entry.findtext("atom:id", "", self.NS) or "").strip()
            arxiv_id = raw_id.rsplit("/", 1)[-1] if raw_id else None
            published = entry.findtext("atom:published", "", self.NS) or ""
            year = int(published[:4]) if len(published) >= 4 and published[:4].isdigit() else None
            if req:
                if req.year_from and year and year < req.year_from:
                    continue
                if req.year_to and year and year > req.year_to:
                    continue

            authors = [
                (a.findtext("atom:name", "", self.NS) or "").strip()
                for a in entry.findall("atom:author", self.NS)
            ]
            abstract = " ".join((entry.findtext("atom:summary", "", self.NS) or "").split()) or None
            pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None

            papers.append(
                Paper(
                    paper_id=make_paper_id(None, arxiv_id, title),
                    arxiv_id=arxiv_id,
                    title=title,
                    authors=[a for a in authors if a],
                    year=year,
                    venue="arXiv",
                    publisher="arXiv",
                    abstract=abstract,
                    cited_by_count=0,
                    oa_pdf_url=pdf_url,
                    source="arxiv",
                    sources_hit=["arxiv"],
                )
            )
        return papers

    async def lookup_id(self, arxiv_id: str, client: httpx.AsyncClient) -> list[Paper]:
        resp = await client.get(self.BASE_URL, params={"id_list": arxiv_id}, timeout=15.0)
        if resp.status_code != 200:
            return []
        return self._parse_feed(resp.text)

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params = {
            "search_query": f"all:{req.query}",
            "start": 0,
            "max_results": min(req.limit * 2, 30),
        }
        resp = await client.get(self.BASE_URL, params=params, timeout=18.0)
        if resp.status_code != 200:
            return []
        return self._parse_feed(resp.text, req=req)


def deduplicate_papers(papers: list[Paper]) -> list[Paper]:
    by_doi: dict[str, Paper] = {}
    by_title: dict[str, Paper] = {}
    merged: list[Paper] = []

    for p in papers:
        norm_t = normalize_title(p.title)
        existing = None
        if p.doi and p.doi in by_doi:
            existing = by_doi[p.doi]
        elif norm_t in by_title:
            existing = by_title[norm_t]

        if existing:
            if not existing.doi and p.doi:
                existing.doi = p.doi
                by_doi[p.doi] = existing
            if not existing.oa_pdf_url and p.oa_pdf_url:
                existing.oa_pdf_url = p.oa_pdf_url
            if (not existing.abstract) or (p.abstract and len(p.abstract) > len(existing.abstract)):
                existing.abstract = p.abstract
            if not existing.arxiv_id and p.arxiv_id:
                existing.arxiv_id = p.arxiv_id
            if not existing.venue and p.venue:
                existing.venue = p.venue
            if existing.publisher in ("Other", "arXiv") and p.publisher not in ("Other", "arXiv"):
                existing.publisher = p.publisher
            if len(p.authors) > len(existing.authors):
                existing.authors = p.authors
            existing.cited_by_count = max(existing.cited_by_count, p.cited_by_count)
            for s in p.sources_hit or [p.source]:
                if s not in existing.sources_hit:
                    existing.sources_hit.append(s)
        else:
            if not p.sources_hit:
                p.sources_hit = [p.source]
            if p.doi:
                by_doi[p.doi] = p
            by_title[norm_t] = p
            merged.append(p)
    return merged


def score_paper_relevance(paper: Paper, query: str) -> float:
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 1]
    title_low = paper.title.lower()
    abs_low = (paper.abstract or "").lower()

    score = 0.0
    if q_tokens:
        title_hits = sum(1 for t in q_tokens if t in title_low)
        abs_hits = sum(1 for t in q_tokens if t in abs_low)
        score += (title_hits / len(q_tokens)) * 45.0
        score += (abs_hits / len(q_tokens)) * 15.0
        if query.strip().lower() in title_low:
            score += 18.0

    # Multi-engine agreement boost
    score += len(paper.sources_hit) * 8.0
    # Citation impact (log-scaled so classics don't drown out recent exact matches)
    score += math.log1p(max(0, paper.cited_by_count)) * 3.2
    # Recency gentle boost
    if paper.year and paper.year >= 2018:
        score += min(paper.year - 2017, 10) * 0.6
    # OA availability bonus
    if paper.oa_pdf_url:
        score += 3.0
    return score


def rank_papers(papers: list[Paper], req: SearchRequest) -> list[Paper]:
    if req.sort_by == "citations":
        return sorted(papers, key=lambda p: (p.cited_by_count, p.year or 0), reverse=True)
    if req.sort_by == "year":
        return sorted(papers, key=lambda p: (p.year or 0, p.cited_by_count), reverse=True)
    return sorted(papers, key=lambda p: score_paper_relevance(p, req.query), reverse=True)


class AggregatedSearcher:
    CACHE_TTL_SEC = 300.0

    def __init__(self, mailto: str = ""):
        self.openalex = OpenAlexClient(mailto=mailto)
        self.semantic_scholar = SemanticScholarClient()
        self.crossref = CrossRefClient(mailto=mailto)
        self.arxiv = ArxivClient()
        self._cache: dict[str, tuple[float, list[Paper]]] = {}

    def _cache_key(self, req: SearchRequest) -> str:
        srcs = ",".join(sorted(req.sources))
        return f"{req.query.strip().lower()}|{req.year_from}|{req.year_to}|{srcs}"

    async def _fetch_raw(self, req: SearchRequest) -> list[Paper]:
        key = self._cache_key(req)
        cached = self._cache.get(key)
        if cached and (time.monotonic() - cached[0]) < self.CACHE_TTL_SEC:
            return [p.model_copy(deep=True) for p in cached[1]]

        q = req.query.strip()
        doi_match = DOI_REGEX.search(q)
        arxiv_match = ARXIV_REGEX.match(q)

        async with httpx.AsyncClient(
            headers={"User-Agent": "ustc-paper-hub/1.2.0 (local-academic-assistant)"},
            follow_redirects=True,
        ) as client:
            tasks = []
            if doi_match:
                doi = normalize_doi(doi_match.group(1))
                if doi:
                    tasks.append(self.openalex.lookup_doi(doi, client))
                    tasks.append(self.crossref.lookup_doi(doi, client))
            elif arxiv_match:
                tasks.append(self.arxiv.lookup_id(arxiv_match.group(1), client))
            else:
                if "openalex" in req.sources:
                    tasks.append(self.openalex.search(req, client))
                if "semantic_scholar" in req.sources:
                    tasks.append(self.semantic_scholar.search(req, client))
                if "crossref" in req.sources:
                    tasks.append(self.crossref.search(req, client))
                if "arxiv" in req.sources:
                    tasks.append(self.arxiv.search(req, client))

            batches = await asyncio.gather(*tasks, return_exceptions=True)

        combined: list[Paper] = []
        for batch in batches:
            if isinstance(batch, list):
                combined.extend(batch)

        deduped = deduplicate_papers(combined)
        self._cache[key] = (time.monotonic(), [p.model_copy(deep=True) for p in deduped])
        return deduped

    async def search(self, req: SearchRequest) -> SearchResponse:
        papers = await self._fetch_raw(req)

        # Apply post-merge filters cleanly
        if req.year_from:
            papers = [p for p in papers if p.year is None or p.year >= req.year_from]
        if req.year_to:
            papers = [p for p in papers if p.year is None or p.year <= req.year_to]
        if req.oa_only:
            papers = [p for p in papers if p.oa_pdf_url]

        publishers = sorted({p.publisher for p in papers if p.publisher})
        if req.publisher and req.publisher != "ALL":
            papers = [p for p in papers if p.publisher.lower() == req.publisher.lower()]

        ranked = rank_papers(papers, req)[: req.limit]
        return SearchResponse(
            query=req.query,
            total=len(ranked),
            available_publishers=publishers,
            papers=ranked,
        )
