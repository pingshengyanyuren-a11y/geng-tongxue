"""OpenAlex 全球开放学术知识图谱插件（Phase 3 国际文献主力引擎）。

特点：
1. 免 API Key、免校园网，毫秒级检索全球 2.5 亿+ 中外学术论文、预印本、会议与学位论文；
2. 内置倒排索引摘要无损还原器（`reconstruct_openalex_abstract`），直接返回精确卷期页码、
   DOI、全球被引频次与合法 Open Access (OA) 免费 PDF 下载直链；
3. 原生支持双向引文网络（References & Cited-by）；
4. 全文拉取采用“OA 免费直链高速直下 -> 无 OA 时自动委托校园门户 DOI 订阅全文解析器”双级联策略。
"""

from __future__ import annotations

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

OPENALEX_API_BASE = "https://api.openalex.org"
POLITE_MAILTO = "scholar-bridge-agent@example.edu"


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """将 OpenAlex 的倒排索引格式摘要无损还原为自然语言完整段落。"""
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    pos_to_word: dict[int, str] = {}
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                pos_to_word[pos] = str(word)
    if not pos_to_word:
        return ""
    max_pos = max(pos_to_word.keys())
    if max_pos > 10000:
        # 防止极端异常索引内存膨胀
        ordered = [word for _, word in sorted(pos_to_word.items())]
    else:
        ordered = [pos_to_word[i] for i in range(max_pos + 1) if i in pos_to_word]
    text = " ".join(ordered)
    return re.sub(r"\s+", " ", text).strip()


def _clean_doi(raw_doi: str | None) -> str:
    """将 'https://doi.org/10.xxxx/...' 规范化为纯净 DOI 字符串 '10.xxxx/...'。"""
    if not raw_doi:
        return ""
    cleaned = str(raw_doi).strip()
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", cleaned, flags=re.I)
    return cleaned.strip()


def _map_openalex_type(work_type: str | None) -> DocType:
    """将 OpenAlex work type 映射为统一 DocType。"""
    wt = (work_type or "").lower()
    if wt in ("dissertation", "thesis"):
        return DocType.THESIS
    if wt in ("proceedings-article", "conference-paper"):
        return DocType.CONFERENCE
    if wt in ("preprint", "posted-content"):
        return DocType.PREPRINT
    if wt in ("book", "book-chapter", "monograph"):
        return DocType.BOOK
    if wt == "standard":
        return DocType.STANDARD
    return DocType.JOURNAL


def parse_openalex_work(work: dict[str, Any]) -> UnifiedPaper:
    """纯函数：将单条 OpenAlex Work JSON 对象转换为标准 UnifiedPaper。"""
    raw_id = str(work.get("id") or "").strip()
    native_id = raw_id.rsplit("/", 1)[-1] if "/" in raw_id else raw_id
    if not native_id:
        native_id = "W_UNKNOWN"

    title = re.sub(r"\s+", " ", str(work.get("display_name") or work.get("title") or "Untitled")).strip()
    doi = _clean_doi(work.get("doi"))

    authors: list[str] = []
    institutions: list[str] = []
    for ship in work.get("authorships") or []:
        author_obj = ship.get("author") or {}
        a_name = str(author_obj.get("display_name") or "").strip()
        if a_name and a_name not in authors:
            authors.append(a_name)
        for inst_obj in ship.get("institutions") or []:
            i_name = str(inst_obj.get("display_name") or "").strip()
            if i_name and i_name not in institutions:
                institutions.append(i_name)

    primary_loc = work.get("primary_location") or {}
    source_obj = primary_loc.get("source") or {}
    venue = str(source_obj.get("display_name") or "").strip()
    issn = str(source_obj.get("issn_l") or "").strip()

    year_val = work.get("publication_year")
    year = int(year_val) if isinstance(year_val, int) else None
    pub_date = str(work.get("publication_date") or "")

    biblio = work.get("biblio") or {}
    volume = str(biblio.get("volume") or "").strip()
    issue = str(biblio.get("issue") or "").strip()
    fp = str(biblio.get("first_page") or "").strip()
    lp = str(biblio.get("last_page") or "").strip()
    if fp and lp and fp != lp:
        pages = f"{fp}-{lp}"
    else:
        pages = fp or lp

    abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))

    keywords: list[str] = []
    for kw_obj in (work.get("keywords") or work.get("concepts") or [])[:8]:
        kw_name = str(kw_obj.get("display_name") or "").strip()
        if kw_name and kw_name not in keywords:
            keywords.append(kw_name)

    cited_count = int(work.get("cited_by_count") or 0)

    # 提取最佳合法免费 OA PDF 地址
    best_oa = work.get("best_oa_location") or {}
    oa_info = work.get("open_access") or {}
    pdf_url = str(best_oa.get("pdf_url") or primary_loc.get("pdf_url") or "").strip()
    if not pdf_url and oa_info.get("is_oa"):
        oa_candidate = str(oa_info.get("oa_url") or "").strip()
        if oa_candidate.lower().endswith(".pdf") or "arxiv.org/pdf/" in oa_candidate.lower():
            pdf_url = oa_candidate

    landing_url = str(primary_loc.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else raw_id)).strip()

    raw_badges: list[str] = []
    if oa_info.get("is_oa"):
        raw_badges.append("OA开放获取")
    if cited_count >= 100:
        raw_badges.append("高被引论文")
    quality_tags = enrich_quality_tags(venue, raw_badges)

    doc_type = _map_openalex_type(work.get("type"))

    return UnifiedPaper(
        uri=f"openalex:{native_id}",
        provider="openalex",
        native_id=native_id,
        title=title,
        authors=authors,
        institutions=institutions,
        venue=venue,
        year=year,
        publish_date=pub_date,
        doc_type=doc_type,
        volume=volume,
        issue=issue,
        pages=pages,
        doi=doi,
        issn_or_cn=issn,
        abstract=abstract,
        keywords=keywords,
        cited_count=cited_count,
        quality_tags=quality_tags,
        url=landing_url,
        pdf_download_url=pdf_url,
        has_pdf_fulltext=bool(pdf_url),
        extra={
            "referenced_works": (work.get("referenced_works") or [])[:30],
        },
    )


class OpenAlexProvider(BaseProvider):
    """OpenAlex 全球开放学术引擎插件（免校园网高速检索全球 SCI / 顶会文献）。"""

    provider_id = "openalex"
    display_name = "OpenAlex 全球开放学术图谱引擎 (国际 SCI / 顶会 / OA 全文)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        """OpenAlex 官方开放 REST API 免登录直连。"""
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="open_rest_api",
            active_origin=OPENALEX_API_BASE,
            entry_url=f"{OPENALEX_API_BASE}/works",
            institution_name="OpenAlex Polite Pool (全球免登录开放接口)",
            browser_running=False,
            message="OpenAlex 全球学术 API 就绪，支持免登录毫秒级检索外文元数据、双向引文与 OA 免费 PDF。",
        )

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """调用 OpenAlex `/works` 接口检索全球文献。"""
        filters: list[str] = []
        if query.year_start and query.year_end:
            if query.year_start == query.year_end:
                filters.append(f"publication_year:{query.year_start}")
            else:
                filters.append(f"publication_year:{query.year_start}-{query.year_end}")
        elif query.year_start:
            filters.append(f"from_publication_date:{query.year_start}-01-01")
        elif query.year_end:
            filters.append(f"to_publication_date:{query.year_end}-12-31")

        sort_map = {
            SortOrder.RELEVANCE: "relevance_score:desc",
            SortOrder.CITED: "cited_by_count:desc",
            SortOrder.DATE: "publication_date:desc",
            SortOrder.DOWNLOADS: "cited_by_count:desc",
        }

        params: dict[str, Any] = {
            "search": query.query.strip(),
            "page": query.page,
            "per-page": min(max(query.limit * 2, 15), 50),
            "sort": sort_map.get(query.sort, "relevance_score:desc"),
            "mailto": POLITE_MAILTO,
        }
        if filters:
            params["filter"] = ",".join(filters)

        async with create_async_http_client(timeout_sec=20.0) as client:
            resp = await client.get(f"{OPENALEX_API_BASE}/works", params=params)
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    f"OpenAlex API 返回异常状态码：{resp.status_code}。",
                )
            payload = resp.json()

        meta = payload.get("meta") or {}
        total_found = int(meta.get("count") or 0)
        works = payload.get("results") or []
        papers = [parse_openalex_work(w) for w in works]

        filtered: list[UnifiedPaper] = []
        for p in papers:
            if query.author and not any(query.author.lower() in a.lower() for a in p.authors):
                continue
            if query.venue and query.venue.lower() not in p.venue.lower():
                continue
            if query.core_only:
                high_tier = {t for t in p.quality_tags if "SCI" in t or "CCF" in t or "顶刊" in t or "Nature" in t or "Science" in t}
                if not high_tier and p.cited_count < 30:
                    continue
            filtered.append(p)

        limited = filtered[: query.limit]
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
        """获取单篇 OpenAlex 文献详情（同时支持 W... ID 或直接传入 DOI）。"""
        clean_id = native_id.strip()
        uri = f"openalex:{clean_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        lookup_path = f"https://doi.org/{clean_id}" if clean_id.startswith("10.") else clean_id
        async with create_async_http_client(timeout_sec=20.0) as client:
            resp = await client.get(
                f"{OPENALEX_API_BASE}/works/{lookup_path}",
                params={"mailto": POLITE_MAILTO},
            )
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.NOT_FOUND,
                    f"未能在 OpenAlex 找到文献 `{clean_id}` (HTTP {resp.status_code})。",
                )
            paper = parse_openalex_work(resp.json())

        self.cache_db.upsert_paper(paper)
        return paper

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """通过 OpenAlex API 秒级获取外文文献的双向引文图谱（无需打开浏览器）。"""
        paper = await self.get_detail(native_id, refresh=False)
        refs: list[UnifiedPaper] = []
        cited_by: list[UnifiedPaper] = []

        async with create_async_http_client(timeout_sec=20.0) as client:
            # 1. 获取参考文献（本文引用了谁）
            if direction in ("both", "refs"):
                ref_urls: list[str] = paper.extra.get("referenced_works") or []
                ref_ids = [u.rsplit("/", 1)[-1] for u in ref_urls[:limit] if u]
                if ref_ids:
                    r_resp = await client.get(
                        f"{OPENALEX_API_BASE}/works",
                        params={
                            "filter": f"openalex_id:{'|'.join(ref_ids)}",
                            "per-page": limit,
                            "mailto": POLITE_MAILTO,
                        },
                    )
                    if r_resp.status_code == 200:
                        refs = [parse_openalex_work(w) for w in (r_resp.json().get("results") or [])]
                        self.cache_db.upsert_papers(refs)

            # 2. 获取引证文献（谁引用了本文，按被引数降序返回最具影响力的后续研究）
            if direction in ("both", "cited-by"):
                c_resp = await client.get(
                    f"{OPENALEX_API_BASE}/works",
                    params={
                        "filter": f"cites:{paper.native_id}",
                        "sort": "cited_by_count:desc",
                        "per-page": limit,
                        "mailto": POLITE_MAILTO,
                    },
                )
                if c_resp.status_code == 200:
                    cited_by = [parse_openalex_work(w) for w in (c_resp.json().get("results") or [])]
                    self.cache_db.upsert_papers(cited_by)

        return CitationNetwork(
            source_uri=paper.uri,
            source_title=paper.title,
            references=refs,
            cited_by=cited_by,
        )

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """获取外文全文：优先高速直下合法免费 OA PDF；若为非 OA 付费墙论文则自动转交校园门户 DOI 解析器。"""
        paper = await self.get_detail(native_id, refresh=False)
        uri = paper.uri
        output_dir = output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        if not force_refresh:
            cached_rec = self.cache_db.get_cached_fulltext_paths(uri)
            if cached_rec and prefer_format == "md" and cached_rec[1]:
                src_md = Path(cached_rec[1])
                dst_md = output_dir / src_md.name
                if src_md.resolve() != dst_md.resolve():
                    shutil.copy2(src_md, dst_md)
                md_text = dst_md.read_text(encoding="utf-8")
                return FulltextResult(
                    uri=uri,
                    title=paper.title,
                    extraction_mode="cached",
                    markdown_path=str(dst_md),
                    raw_file_path=cached_rec[2],
                    char_count=len(md_text),
                    line_count=len(md_text.splitlines()),
                    outline=extract_markdown_outline(md_text),
                    preview=md_text[:600],
                    notice="已直接复用本地缓存的外文全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_stem = f"{sanitize_filename(paper.title)}_{paper.native_id}"
        cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"

        # 通道 A：直接下载合法免费 Open Access PDF（如 arXiv / PMC / HESS / Nature Comms OA）
        if paper.pdf_download_url:
            try:
                async with create_async_http_client(timeout_sec=45.0) as client:
                    resp = await client.get(paper.pdf_download_url)
                    if resp.status_code == 200 and resp.content[:5].startswith(b"%PDF"):
                        cached_pdf.write_bytes(resp.content)
                        self.rate_limiter.record_download(self.provider_id)
                        out_pdf = output_dir / cached_pdf.name
                        if cached_pdf.resolve() != out_pdf.resolve():
                            shutil.copy2(cached_pdf, out_pdf)

                        if prefer_format == "pdf":
                            self.cache_db.save_fulltext_record(uri, "pdf_converted", None, str(cached_pdf))
                            return FulltextResult(
                                uri=uri,
                                title=paper.title,
                                extraction_mode="pdf_converted",
                                raw_file_path=str(out_pdf),
                                notice="已通过 OpenAlex 免费 OA 通道下载原始 PDF。",
                            )

                        md_text = convert_pdf_to_markdown(cached_pdf, paper=paper)
                        cached_md = cache_archive_dir / f"{safe_stem}.md"
                        out_md = output_dir / f"{safe_stem}.md"
                        cached_md.write_text(md_text, encoding="utf-8")
                        if cached_md.resolve() != out_md.resolve():
                            shutil.copy2(cached_md, out_md)
                        self.cache_db.save_fulltext_record(uri, "pdf_converted", str(cached_md), str(cached_pdf))
                        return FulltextResult(
                            uri=uri,
                            title=paper.title,
                            extraction_mode="pdf_converted",
                            markdown_path=str(out_md),
                            raw_file_path=str(out_pdf),
                            char_count=len(md_text),
                            line_count=len(md_text.splitlines()),
                            outline=extract_markdown_outline(md_text),
                            preview=md_text[:600],
                            notice="已通过免费 Open Access 直链下载外文 PDF 并自动转为结构化 Markdown。",
                        )
            except Exception:
                pass

        # 通道 B：无可用 OA PDF 直链时，若有 DOI 则自动升级走校园图书馆订阅付费墙全文解析器！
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
            f"文献《{paper.title}》无免费开放获取 PDF 直链，且缺少 DOI 无法通过校园订阅通道解析。",
            action_hint="可使用 `acad detail` 阅读其完整摘要与引文网络。",
        )
