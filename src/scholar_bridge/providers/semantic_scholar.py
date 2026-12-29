"""Semantic Scholar (S2) 国际计算机与人工智能强项学术图谱插件。

特点：
1. 官方 Graph API v1 直连，额外提供“高影响力引用数（Influential Citations）”；
2. 支持可选环境变量 `S2_API_KEY` 提升速率配额；若公共匿名池偶发 HTTP 429 限流，
   自动给出清晰提示引导切换或由多源联邦检索器无缝降级至零限流的 `openalex`；
3. 全文获取同样采用“S2 OA PDF 直下优先 -> 校园门户 DOI 订阅解析兜底”双级联机制。
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
from typing import Any

from scholar_bridge.core.config import get_default_papers_cache_dir
from scholar_bridge.core.converter import (
    convert_pdf_to_markdown,
    extract_markdown_outline,
    sanitize_filename,
)
from scholar_bridge.core.http_client import create_async_http_client
from scholar_bridge.core.models import (
    AuthStatus,
    CitationNetwork,
    DocType,
    ErrorCode,
    FulltextResult,
    ScholarBridgeError,
    SearchQuery,
    SearchResultPage,
    SortOrder,
    UnifiedPaper,
)
from scholar_bridge.core.ranking import enrich_quality_tags
from scholar_bridge.providers.base import BaseProvider

S2_API_BASE = "https://api.semanticscholar.org/graph/v1"
S2_PAPER_FIELDS = (
    "paperId,title,authors,venue,year,publicationDate,citationCount,"
    "influentialCitationCount,abstract,openAccessPdf,externalIds,journal,publicationTypes"
)


def parse_s2_paper(item: dict[str, Any]) -> UnifiedPaper:
    """纯函数：将 Semantic Scholar Graph API 返回的论文 JSON 转换为 UnifiedPaper。"""
    paper_id = str(item.get("paperId") or "").strip() or "s2_unknown"
    title = re.sub(r"\s+", " ", str(item.get("title") or "Untitled")).strip()

    authors = [
        str(a.get("name") or "").strip()
        for a in (item.get("authors") or [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    ]

    journal_obj = item.get("journal") or {}
    venue = str(journal_obj.get("name") or item.get("venue") or "").strip()
    volume = str(journal_obj.get("volume") or "").strip()
    pages = str(journal_obj.get("pages") or "").strip()

    year_raw = item.get("year")
    year = int(year_raw) if isinstance(year_raw, int) else None
    pub_date = str(item.get("publicationDate") or "")

    ext_ids = item.get("externalIds") or {}
    doi = str(ext_ids.get("DOI") or "").strip()
    arxiv_id = str(ext_ids.get("ArXiv") or "").strip()

    oa_obj = item.get("openAccessPdf") or {}
    pdf_url = str(oa_obj.get("url") or "").strip()
    if not pdf_url and arxiv_id:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"

    cited_count = int(item.get("citationCount") or 0)
    inf_cited = int(item.get("influentialCitationCount") or 0)

    pub_types = [str(x).lower() for x in (item.get("publicationTypes") or [])]
    if "conference" in pub_types:
        doc_type = DocType.CONFERENCE
    elif not venue and arxiv_id:
        doc_type = DocType.PREPRINT
        venue = f"arXiv:{arxiv_id}"
    else:
        doc_type = DocType.JOURNAL

    raw_badges: list[str] = []
    if pdf_url:
        raw_badges.append("OA开放获取")
    if inf_cited >= 15:
        raw_badges.append(f"高影响引用({inf_cited})")
    quality_tags = enrich_quality_tags(venue, raw_badges)

    landing_url = f"https://doi.org/{doi}" if doi else f"https://www.semanticscholar.org/paper/{paper_id}"

    return UnifiedPaper(
        uri=f"s2:{paper_id}",
        provider="s2",
        native_id=paper_id,
        title=title,
        authors=authors,
        venue=venue,
        year=year,
        publish_date=pub_date,
        doc_type=doc_type,
        volume=volume,
        pages=pages,
        doi=doi,
        abstract=str(item.get("abstract") or "").strip(),
        cited_count=cited_count,
        quality_tags=quality_tags,
        url=landing_url,
        pdf_download_url=pdf_url,
        has_pdf_fulltext=bool(pdf_url),
        extra={"influential_citation_count": inf_cited, "arxiv_id": arxiv_id},
    )


class SemanticScholarProvider(BaseProvider):
    """Semantic Scholar 国际学术图谱引擎插件。"""

    provider_id = "s2"
    display_name = "Semantic Scholar 国际学术图谱引擎 (AI/CS 强项 & 高影响引用)"
    requires_browser_auth = False

    def _headers(self) -> dict[str, str]:
        api_key = os.environ.get("S2_API_KEY", "").strip()
        return {"x-api-key": api_key} if api_key else {}

    async def check_auth(self) -> AuthStatus:
        has_key = bool(os.environ.get("S2_API_KEY", "").strip())
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="api_key" if has_key else "public_anonymous_api",
            active_origin=S2_API_BASE,
            entry_url=f"{S2_API_BASE}/paper/search",
            institution_name="Semantic Scholar API Key" if has_key else "Semantic Scholar Public Pool",
            browser_running=False,
            message="Semantic Scholar API 就绪（若公共池偶发 429 限流可无缝切换 `--provider openalex`）。",
        )

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """检索 Semantic Scholar 全球文献。"""
        await self.rate_limiter.wait_before_request(self.provider_id)

        params: dict[str, Any] = {
            "query": query.query.strip(),
            "offset": (query.page - 1) * query.limit,
            "limit": min(max(query.limit * 2, 15), 50),
            "fields": S2_PAPER_FIELDS,
        }
        if query.year_start and query.year_end:
            params["year"] = f"{query.year_start}-{query.year_end}"
        elif query.year_start:
            params["year"] = f"{query.year_start}-"
        elif query.year_end:
            params["year"] = f"-{query.year_end}"

        async with create_async_http_client(timeout_sec=20.0, headers=self._headers()) as client:
            resp = await client.get(f"{S2_API_BASE}/paper/search", params=params)
            if resp.status_code == 429:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    "Semantic Scholar 公共匿名池当前请求繁忙（HTTP 429）。",
                    action_hint="请直接使用零限流的主力外文源 `--provider openalex`（或设置环境变量 S2_API_KEY）。",
                )
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    f"Semantic Scholar API 返回异常状态码：{resp.status_code}。",
                )
            payload = resp.json()

        total_found = int(payload.get("total") or 0)
        raw_items = payload.get("data") or []
        papers = [parse_s2_paper(it) for it in raw_items if isinstance(it, dict) and it.get("paperId")]

        if query.sort == SortOrder.CITED:
            papers.sort(key=lambda x: x.cited_count, reverse=True)
        elif query.sort == SortOrder.DATE:
            papers.sort(key=lambda x: (x.year or 0, x.publish_date), reverse=True)

        limited = papers[: query.limit]
        self.cache_db.upsert_papers(limited)

        return SearchResultPage(
            provider=self.provider_id,
            query=query.query,
            page=query.page,
            total_found=total_found,
            returned_count=len(limited),
            items=limited,
        )

    async def get_detail(self, native_id: str, refresh: bool = False) -> UnifiedPaper:
        """获取单篇 Semantic Scholar 文献详情。"""
        uri = f"s2:{native_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        await self.rate_limiter.wait_before_request(self.provider_id)
        async with create_async_http_client(timeout_sec=20.0, headers=self._headers()) as client:
            resp = await client.get(
                f"{S2_API_BASE}/paper/{native_id}",
                params={"fields": S2_PAPER_FIELDS},
            )
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.NOT_FOUND,
                    f"未能在 Semantic Scholar 找到文献 `{native_id}` (HTTP {resp.status_code})。",
                )
            paper = parse_s2_paper(resp.json())

        self.cache_db.upsert_paper(paper)
        return paper

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """获取 Semantic Scholar 双向引文网络。"""
        paper = await self.get_detail(native_id, refresh=False)
        refs: list[UnifiedPaper] = []
        cited_by: list[UnifiedPaper] = []

        async with create_async_http_client(timeout_sec=20.0, headers=self._headers()) as client:
            if direction in ("both", "refs"):
                r_resp = await client.get(
                    f"{S2_API_BASE}/paper/{native_id}/references",
                    params={"fields": S2_PAPER_FIELDS, "limit": limit},
                )
                if r_resp.status_code == 200:
                    for row in r_resp.json().get("data") or []:
                        cited_p = (row or {}).get("citedPaper")
                        if isinstance(cited_p, dict) and cited_p.get("paperId"):
                            refs.append(parse_s2_paper(cited_p))
                    self.cache_db.upsert_papers(refs)

            if direction in ("both", "cited-by"):
                c_resp = await client.get(
                    f"{S2_API_BASE}/paper/{native_id}/citations",
                    params={"fields": S2_PAPER_FIELDS, "limit": limit},
                )
                if c_resp.status_code == 200:
                    for row in c_resp.json().get("data") or []:
                        citing_p = (row or {}).get("citingPaper")
                        if isinstance(citing_p, dict) and citing_p.get("paperId"):
                            cited_by.append(parse_s2_paper(citing_p))
                    self.cache_db.upsert_papers(cited_by)

        return CitationNetwork(source_uri=paper.uri, source_title=paper.title, references=refs, cited_by=cited_by)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """优先下载 OA PDF，若遇付费墙则自动转交校园门户 DOI 订阅全文解析器。"""
        paper = await self.get_detail(native_id, refresh=False)
        output_dir = output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        if paper.pdf_download_url:
            self.rate_limiter.check_download_quota(self.provider_id)
            cache_archive_dir = get_default_papers_cache_dir()
            safe_stem = f"{sanitize_filename(paper.title)}_s2_{paper.native_id[:12]}"
            cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"
            try:
                async with create_async_http_client(timeout_sec=45.0) as client:
                    resp = await client.get(paper.pdf_download_url)
                    if resp.status_code == 200 and resp.content[:5].startswith(b"%PDF"):
                        cached_pdf.write_bytes(resp.content)
                        self.rate_limiter.record_download(self.provider_id)
                        out_pdf = output_dir / cached_pdf.name
                        if cached_pdf.resolve() != out_pdf.resolve():
                            shutil.copy2(cached_pdf, out_pdf)
                        md_text = convert_pdf_to_markdown(cached_pdf, paper=paper)
                        cached_md = cache_archive_dir / f"{safe_stem}.md"
                        out_md = output_dir / f"{safe_stem}.md"
                        cached_md.write_text(md_text, encoding="utf-8")
                        if cached_md.resolve() != out_md.resolve():
                            shutil.copy2(cached_md, out_md)
                        self.cache_db.save_fulltext_record(paper.uri, "pdf_converted", str(cached_md), str(cached_pdf))
                        return FulltextResult(
                            uri=paper.uri,
                            title=paper.title,
                            extraction_mode="pdf_converted",
                            markdown_path=str(out_md),
                            raw_file_path=str(out_pdf),
                            char_count=len(md_text),
                            line_count=len(md_text.splitlines()),
                            outline=extract_markdown_outline(md_text),
                            preview=md_text[:600],
                            notice="已下载 Semantic Scholar OA PDF 并转为结构化 Markdown。",
                        )
            except Exception:
                pass

        if paper.doi:
            from scholar_bridge.providers.doi_resolver import InstitutionalDOIProvider

            doi_prov = InstitutionalDOIProvider(
                profile_name=self.profile_name,
                cache_db=self.cache_db,
                rate_limiter=self.rate_limiter,
            )
            return await doi_prov.fetch_fulltext(
                native_id=paper.doi,
                output_dir=output_dir,
                prefer_format=prefer_format,
                force_refresh=force_refresh,
            )

        raise ScholarBridgeError(
            ErrorCode.FULLTEXT_UNAVAILABLE,
            f"文献《{paper.title}》无公开 OA PDF 且缺少 DOI。",
        )
