"""Aggregated academic metadata search across OpenAlex and arXiv."""

from __future__ import annotations

import asyncio
import hashlib
import re
import xml.etree.ElementTree as ET
from typing import Optional

import httpx

from .models import Paper, SearchRequest, SearchResponse


def normalize_doi(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    cleaned = raw.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :]
    return cleaned or None


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())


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


class OpenAlexClient:
    BASE_URL = "https://api.openalex.org/works"

    def __init__(self, mailto: str = ""):
        self.mailto = mailto

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params: dict[str, str | int] = {
            "search": req.query,
            "per-page": req.limit,
        }
        filters: list[str] = []
        if req.year_from:
            filters.append(f"from_publication_date:{req.year_from}-01-01")
        if req.year_to:
            filters.append(f"to_publication_date:{req.year_to}-12-31")
        if filters:
            params["filter"] = ",".join(filters)
        if self.mailto and "@" in self.mailto:
            params["mailto"] = self.mailto

        resp = await client.get(self.BASE_URL, params=params, timeout=20.0)
        resp.raise_for_status()
        data = resp.json()

        papers: list[Paper] = []
        for item in data.get("results", []):
            title = (item.get("display_name") or "").strip()
            if not title:
                continue
            doi = normalize_doi(item.get("doi"))
            authors = [
                a["author"]["display_name"]
                for a in item.get("authorships", [])
                if a.get("author", {}).get("display_name")
            ]
            primary_loc = item.get("primary_location") or {}
            source_obj = primary_loc.get("source") or {}
            venue = source_obj.get("display_name")
            best_oa = item.get("best_oa_location") or {}
            oa_pdf = best_oa.get("pdf_url") or (item.get("open_access") or {}).get("oa_url")
            abstract = reconstruct_openalex_abstract(item.get("abstract_inverted_index"))

            papers.append(
                Paper(
                    paper_id=make_paper_id(doi, None, title),
                    doi=doi,
                    title=title,
                    authors=authors,
                    year=item.get("publication_year"),
                    venue=venue,
                    abstract=abstract,
                    cited_by_count=int(item.get("cited_by_count") or 0),
                    oa_pdf_url=oa_pdf,
                    source="openalex",
                )
            )
        return papers


class ArxivClient:
    BASE_URL = "https://export.arxiv.org/api/query"
    NS = {"atom": "http://www.w3.org/2005/Atom"}

    async def search(self, req: SearchRequest, client: httpx.AsyncClient) -> list[Paper]:
        params = {
            "search_query": f"all:{req.query}",
            "start": 0,
            "max_results": req.limit,
        }
        resp = await client.get(self.BASE_URL, params=params, timeout=20.0)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)

        papers: list[Paper] = []
        for entry in root.findall("atom:entry", self.NS):
            title = " ".join((entry.findtext("atom:title", "", self.NS) or "").split())
            if not title:
                continue
            raw_id = (entry.findtext("atom:id", "", self.NS) or "").strip()
            arxiv_id = raw_id.rsplit("/", 1)[-1] if raw_id else None
            published = entry.findtext("atom:published", "", self.NS) or ""
            year = int(published[:4]) if len(published) >= 4 and published[:4].isdigit() else None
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
                    abstract=abstract,
                    cited_by_count=0,
                    oa_pdf_url=pdf_url,
                    source="arxiv",
                )
            )
        return papers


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
            if not existing.oa_pdf_url and p.oa_pdf_url:
                existing.oa_pdf_url = p.oa_pdf_url
            if not existing.abstract and p.abstract:
                existing.abstract = p.abstract
            if not existing.arxiv_id and p.arxiv_id:
                existing.arxiv_id = p.arxiv_id
            existing.cited_by_count = max(existing.cited_by_count, p.cited_by_count)
        else:
            if p.doi:
                by_doi[p.doi] = p
            by_title[norm_t] = p
            merged.append(p)
    return merged


class AggregatedSearcher:
    def __init__(self, mailto: str = ""):
        self.openalex = OpenAlexClient(mailto=mailto)
        self.arxiv = ArxivClient()

    async def search(self, req: SearchRequest) -> SearchResponse:
        async with httpx.AsyncClient(
            headers={"User-Agent": "ustc-paper-hub/0.1.0 (local-academic-assistant)"},
            follow_redirects=True,
        ) as client:
            tasks = []
            if "openalex" in req.sources:
                tasks.append(self.openalex.search(req, client))
            if "arxiv" in req.sources:
                tasks.append(self.arxiv.search(req, client))

            batches = await asyncio.gather(*tasks, return_exceptions=True)

        combined: list[Paper] = []
        for batch in batches:
            if isinstance(batch, list):
                combined.extend(batch)

        deduped = deduplicate_papers(combined)[: req.limit]
        return SearchResponse(query=req.query, total=len(deduped), papers=deduped)
