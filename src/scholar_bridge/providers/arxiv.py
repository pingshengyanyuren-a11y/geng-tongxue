"""arXiv 国际权威预印本开放 API 插件（`--provider arxiv`）。

基于官方 Atom XML 接口（`https://export.arxiv.org/api/query`），免代理、免登录，
毫秒级获取最新人工智能、计算机、物理、数学、定量生物等学科前沿预印本与官方 PDF 全文。
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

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
from scholar_bridge.providers.base import BaseProvider

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def parse_arxiv_atom_xml(xml_text: str) -> tuple[list[UnifiedPaper], int]:
    """纯函数：解析 arXiv 官方 Atom XML 响应为标准 UnifiedPaper 列表。"""
    root = ET.fromstring(xml_text)
    total_el = root.find("{http://a9.com/-/spec/opensearch/1.1/}totalResults")
    total_found = int(total_el.text.strip()) if total_el is not None and total_el.text and total_el.text.strip().isdigit() else 0

    papers: list[UnifiedPaper] = []
    for entry in root.findall("atom:entry", ATOM_NS):
        id_el = entry.find("atom:id", ATOM_NS)
        raw_id_url = (id_el.text or "").strip() if id_el is not None else ""
        if not raw_id_url or "api/errors" in raw_id_url:
            continue
        arxiv_id = raw_id_url.rsplit("/abs/", 1)[-1].strip()
        # 去除版本号以便规范展示，保留带版本的下载能力
        base_arxiv_id = re.sub(r"v\d+$", "", arxiv_id)

        title_el = entry.find("atom:title", ATOM_NS)
        title = re.sub(r"\s+", " ", (title_el.text or "").strip()) if title_el is not None else ""
        if not title:
            continue

        summary_el = entry.find("atom:summary", ATOM_NS)
        abstract = re.sub(r"\s+", " ", (summary_el.text or "").strip()) if summary_el is not None else ""

        authors = []
        for a_el in entry.findall("atom:author", ATOM_NS):
            n_el = a_el.find("atom:name", ATOM_NS)
            if n_el is not None and n_el.text and n_el.text.strip():
                authors.append(n_el.text.strip())

        pub_el = entry.find("atom:published", ATOM_NS)
        pub_raw = (pub_el.text or "").strip() if pub_el is not None else ""
        pub_date = pub_raw[:10] if len(pub_raw) >= 10 else ""
        year = int(pub_date[:4]) if len(pub_date) >= 4 and pub_date[:4].isdigit() else None

        doi_el = entry.find("arxiv:doi", ATOM_NS)
        doi = (doi_el.text or "").strip() if doi_el is not None and doi_el.text else ""

        jref_el = entry.find("arxiv:journal_ref", ATOM_NS)
        jref = re.sub(r"\s+", " ", (jref_el.text or "").strip()) if jref_el is not None and jref_el.text else ""

        prim_cat = entry.find("arxiv:primary_category", ATOM_NS)
        cat_term = str(prim_cat.attrib.get("term") or "") if prim_cat is not None else ""
        venue = jref if jref else (f"arXiv ({cat_term})" if cat_term else "arXiv Preprint")

        pdf_url = f"https://arxiv.org/pdf/{base_arxiv_id}.pdf"
        tags = ["arXiv预印本", "OA开放获取"]
        if cat_term:
            tags.append(cat_term)

        papers.append(
            UnifiedPaper(
                uri=f"arxiv:{base_arxiv_id}",
                provider="arxiv",
                native_id=base_arxiv_id,
                title=title,
                authors=authors,
                venue=venue,
                year=year,
                publish_date=pub_date,
                doc_type=DocType.PREPRINT,
                doi=doi,
                abstract=abstract,
                keywords=[cat_term] if cat_term else [],
                quality_tags=tags,
                url=f"https://arxiv.org/abs/{base_arxiv_id}",
                pdf_download_url=pdf_url,
                has_pdf_fulltext=True,
            )
        )

    if total_found == 0 and papers:
        total_found = len(papers)
    return papers, total_found


class ArxivProvider(BaseProvider):
    """arXiv 官方开放 API 数据源插件。"""

    provider_id = "arxiv"
    display_name = "arXiv 国际开放预印本库 (AI / CS / 物理 / 数学官方直连)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="open_atom_api",
            active_origin="https://export.arxiv.org",
            entry_url=ARXIV_API_URL,
            institution_name="arXiv Open API (免登录开放获取)",
            browser_running=False,
            message="arXiv 官方 API 就绪，支持免登录检索与直接下载 PDF 转 Markdown。",
        )

    async def search(self, query: SearchQuery) -> SearchResultPage:
        await self.rate_limiter.wait_before_request(self.provider_id)
        prefix = "ti" if query.field == "title" else ("au" if query.field == "author" else "all")
        sort_by = "submittedDate" if query.sort == SortOrder.DATE else "relevance"
        params = {
            "search_query": f"{prefix}:{query.query.strip()}",
            "start": (query.page - 1) * query.limit,
            "max_results": min(max(query.limit * 2, 15), 40),
            "sortBy": sort_by,
            "sortOrder": "descending",
        }
        async with create_async_http_client(timeout_sec=20.0) as client:
            resp = await client.get(ARXIV_API_URL, params=params)
            if resp.status_code != 200:
                raise ScholarBridgeError(ErrorCode.PROVIDER_ERROR, f"arXiv API 返回异常：{resp.status_code}")
            papers, total_found = parse_arxiv_atom_xml(resp.text)

        filtered = [
            p
            for p in papers
            if (not query.year_start or not p.year or p.year >= query.year_start)
            and (not query.year_end or not p.year or p.year <= query.year_end)
        ]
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
        clean_id = re.sub(r"^arxiv:", "", native_id.strip(), flags=re.I)
        uri = f"arxiv:{clean_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        async with create_async_http_client(timeout_sec=20.0) as client:
            resp = await client.get(ARXIV_API_URL, params={"id_list": clean_id})
            if resp.status_code != 200:
                raise ScholarBridgeError(ErrorCode.NOT_FOUND, f"未找到 arXiv 文献 `{clean_id}`。")
            papers, _ = parse_arxiv_atom_xml(resp.text)
            if not papers:
                raise ScholarBridgeError(ErrorCode.NOT_FOUND, f"未找到 arXiv 文献 `{clean_id}`。")
        self.cache_db.upsert_paper(papers[0])
        return papers[0]

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        paper = await self.get_detail(native_id, refresh=False)
        return CitationNetwork(source_uri=paper.uri, source_title=paper.title)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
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
                    notice="已直接复用本地缓存的 arXiv 全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_stem = f"{sanitize_filename(paper.title)}_arxiv_{paper.native_id.replace('/', '_')}"
        cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"

        async with create_async_http_client(timeout_sec=45.0) as client:
            resp = await client.get(paper.pdf_download_url)
            if resp.status_code != 200 or not resp.content[:5].startswith(b"%PDF"):
                raise ScholarBridgeError(ErrorCode.FULLTEXT_UNAVAILABLE, f"arXiv PDF 下载失败 (HTTP {resp.status_code})。")
            cached_pdf.write_bytes(resp.content)

        self.rate_limiter.record_download(self.provider_id)
        out_pdf = output_dir / cached_pdf.name
        if cached_pdf.resolve() != out_pdf.resolve():
            shutil.copy2(cached_pdf, out_pdf)

        if prefer_format == "pdf":
            self.cache_db.save_fulltext_record(uri, "pdf_converted", None, str(cached_pdf))
            return FulltextResult(uri=uri, title=paper.title, extraction_mode="pdf_converted", raw_file_path=str(out_pdf))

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
            notice="已下载 arXiv 官方 PDF 并转为结构化 Markdown。",
        )
