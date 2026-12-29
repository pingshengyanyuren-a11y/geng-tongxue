"""国家哲学社会科学文献中心（NCPSSD）国家级公益开放数据源插件。

特点：
1. 中国社会科学院主办的国家级哲学社会科学公益平台，涵盖数千万篇中文人文社科期刊论文；
2. 基于官方 JSON 检索接口 `/searchHandler/search` 纯异步 HTTP 直连，免校园网即可秒级返回完整摘要、
   作者机构、起止页码及免费 PDF 直链；
3. 自动对接 `core.ranking` 标注 CSSCI / 北大核心 / AMI 核心，并支持直下官方 PDF 转为 Markdown。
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

NCPSSD_BASE_URL = "https://www.ncpssd.cn"


def _strip_html_tags(raw: str | None) -> str:
    """移除检索高亮标签（如 <font color='red'><b>...</b></font>）。"""
    if not raw:
        return ""
    return re.sub(r"<[^>]+>", "", str(raw)).strip()


def _clean_indexed_items(raw: str | None) -> list[str]:
    """清洗带角标编号的作者或机构列表（例如 '庞华[1,3];吴璨[2]' -> ['庞华', '吴璨']）。"""
    if not raw:
        return []
    cleaned = _strip_html_tags(raw)
    items: list[str] = []
    for part in re.split(r"[;；]+", cleaned):
        item = re.sub(r"\[[0-9,\s]+\]", "", part).strip()
        if item and item not in items:
            items.append(item)
    return items


def parse_ncpssd_json_rows(rows: list[dict[str, Any]]) -> list[UnifiedPaper]:
    """纯函数：将国家哲社科文献中心 `/searchHandler/search` 返回的 JSON rows 转换为 UnifiedPaper 列表。"""
    papers: list[UnifiedPaper] = []
    for row in rows:
        native_id = str(row.get("id") or row.get("data_id") or "").strip()
        title = _strip_html_tags(row.get("title") or row.get("ik_title"))
        if not native_id or not title:
            continue

        authors = _clean_indexed_items(row.get("creator") or row.get("ik_creator"))
        institutions = _clean_indexed_items(row.get("institutions"))
        venue = _strip_html_tags(row.get("cbw_name") or row.get("tspress"))

        year_raw = str(row.get("years") or "").strip()
        year = int(year_raw) if year_raw.isdigit() else None
        date_raw = str(row.get("date") or "")
        pub_date = date_raw[:10] if len(date_raw) >= 10 else year_raw

        issue = str(row.get("num") or "").strip()
        if issue == "null":
            issue = ""

        begin_p = str(row.get("beginpage") or "").strip()
        end_p = str(row.get("endpage") or "").strip()
        if begin_p and end_p and begin_p != "null" and end_p != "null":
            pages = f"{begin_p}-{end_p}"
        elif begin_p and begin_p != "null":
            pages = begin_p
        else:
            pages = ""

        abstract = _strip_html_tags(row.get("remark") or row.get("ik_remark"))
        subj_raw = _strip_html_tags(row.get("subject") or row.get("ik_subject"))
        keywords = [k.strip() for k in re.split(r"[;；,，]+", subj_raw) if k.strip()]

        pdf_url = str(row.get("pdfurl") or "").strip()
        if pdf_url == "null":
            pdf_url = ""

        type_label = str(row.get("type") or "")
        doc_type = DocType.BOOK if "古籍" in type_label or "图书" in type_label else DocType.JOURNAL

        raw_badges = ["国家哲社科公益库"]
        if pdf_url:
            raw_badges.append("OA免费PDF")
        quality_tags = enrich_quality_tags(venue, raw_badges)

        detail_url = f"{NCPSSD_BASE_URL}/Literature/articleinfo?id={native_id}"

        papers.append(
            UnifiedPaper(
                uri=f"ncpssd:{native_id}",
                provider="ncpssd",
                native_id=native_id,
                title=title,
                authors=authors,
                institutions=institutions,
                venue=venue,
                year=year,
                publish_date=pub_date,
                doc_type=doc_type,
                issue=issue,
                pages=pages,
                abstract=abstract,
                keywords=keywords,
                quality_tags=quality_tags,
                url=detail_url,
                pdf_download_url=pdf_url,
                has_pdf_fulltext=bool(pdf_url),
            )
        )
    return papers


class NCPSSDProvider(BaseProvider):
    """国家哲学社会科学文献中心（NCPSSD）开放 JSON API 数据源插件。"""

    provider_id = "ncpssd"
    display_name = "国家哲学社会科学文献中心 (NCPSSD 免费全文库)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        """NCPSSD 支持免校园网直接执行文献元数据与开放 PDF 检索。"""
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="open_json_api",
            active_origin=NCPSSD_BASE_URL,
            entry_url=f"{NCPSSD_BASE_URL}/Literature/articlelist",
            institution_name="国家级哲学社会科学公益平台 (免校园网)",
            browser_running=False,
            message="国家哲社科文献中心 JSON 接口就绪，无需校园网登录即可检索海量中文社科论文。",
        )

    def _build_query_expression(self, query: SearchQuery) -> tuple[str, str]:
        """构造符合 NCPSSD 搜索引擎语法的布尔查询表达式（支持空格分隔多关键词 AND 组合）。"""
        raw_kw = re.sub(r'["\\]', "", query.query.strip())
        terms = [t.strip() for t in raw_kw.split() if t.strip()] or [raw_kw]

        def _term_clause(t: str) -> str:
            if query.field == "title":
                return f'(IKTE="{t}" OR IKPYTE="{t}" OR IKET="{t}")'
            if query.field == "author":
                return f'IKCR="{t}"'
            return f'(IKTE="{t}" OR IKPYTE="{t}" OR IKST="{t}" OR IKET="{t}" OR IKSE="{t}")'

        expr = " AND ".join(_term_clause(t) for t in terms)
        label = "题名" if query.field == "title" else ("作者" if query.field == "author" else "题名/关键词")
        cond = f'{label}="{raw_kw}"'
        return expr, cond

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """调用国家哲社科文献中心 `/searchHandler/search` JSON 接口执行检索。"""
        await self.rate_limiter.wait_before_request(self.provider_id)
        q_expr, cond = self._build_query_expression(query)

        sort_str = (
            "date|DESC,synUpdateType|DESC,id|DESC"
            if query.sort == SortOrder.DATE
            else "synUpdateType|DESC,date|DESC,ik_subject|DESC,id|DESC"
        )

        # 请求略多条数以便应用本地年份与核心期刊二次过滤
        fetch_size = min(max(query.limit * 2, 15), 40)

        async with create_async_http_client(timeout_sec=20.0) as client:
            await client.get(f"{NCPSSD_BASE_URL}/Literature/articlelist")
            resp = await client.post(
                f"{NCPSSD_BASE_URL}/searchHandler/search",
                data={
                    "search": q_expr,
                    "pageNum": query.page,
                    "pageSize": fetch_size,
                    "sort": sort_str,
                    "sType": 0,
                    "ajaxKeys": query.query.strip(),
                    "customShowCondition": cond,
                },
                headers={
                    "Referer": f"{NCPSSD_BASE_URL}/Literature/articlelist",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    f"国家哲社科文献中心接口返回异常状态码：{resp.status_code}。",
                )
            payload = resp.json()

        data_block = payload.get("data") or {}
        total_found = int(data_block.get("total") or 0)
        rows = data_block.get("rows") or []
        papers = parse_ncpssd_json_rows(rows)

        filtered: list[UnifiedPaper] = []
        core_markers = {"北大核心", "CSSCI", "CSCD", "AMI核心", "CCF-T1中文", "CCF-T2中文"}
        for p in papers:
            if query.year_start and p.year and p.year < query.year_start:
                continue
            if query.year_end and p.year and p.year > query.year_end:
                continue
            if query.author and not any(query.author.lower() in a.lower() for a in p.authors):
                continue
            if query.venue and query.venue.lower() not in p.venue.lower():
                continue
            if query.core_only and not (set(p.quality_tags) & core_markers):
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
        """读取国家哲社科文献详情（由于列表接口已含完整摘要与页码，缓存命中即可直接返回）。"""
        uri = f"ncpssd:{native_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and not refresh:
            return cached

        raise ScholarBridgeError(
            ErrorCode.NOT_FOUND,
            f"本地缓存中未找到文献 `{uri}`。",
            action_hint="请先运行 `acad search <关键词> --provider ncpssd` 检索以自动缓存该文献完整元数据与 PDF 地址。",
        )

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """NCPSSD 接口暂不返回引文图谱，返回标准空列表结构。"""
        paper = await self.get_detail(native_id, refresh=False)
        return CitationNetwork(source_uri=paper.uri, source_title=paper.title)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """下载国家哲社科文献中心公益免费 PDF 并转换为结构化 Markdown。"""
        uri = f"ncpssd:{native_id}"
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
                paper_cached = self.cache_db.get_paper(uri)
                return FulltextResult(
                    uri=uri,
                    title=paper_cached.title if paper_cached else dst_md.stem,
                    extraction_mode="cached",
                    markdown_path=str(dst_md),
                    raw_file_path=cached_rec[2],
                    char_count=len(md_text),
                    line_count=len(md_text.splitlines()),
                    outline=extract_markdown_outline(md_text),
                    preview=md_text[:600],
                    notice="已直接复用本地缓存的国家哲社科全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        paper = await self.get_detail(native_id, refresh=False)
        if not paper.pdf_download_url:
            raise ScholarBridgeError(
                ErrorCode.FULLTEXT_UNAVAILABLE,
                f"文献《{paper.title}》在国家哲社科中心暂无公开 PDF 直链。",
            )

        await self.rate_limiter.wait_before_request(self.provider_id)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_stem = f"{sanitize_filename(paper.title)}_ncpssd_{native_id[-12:]}"
        cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"

        async with create_async_http_client(timeout_sec=45.0) as client:
            resp = await client.get(
                paper.pdf_download_url,
                headers={"Referer": f"{NCPSSD_BASE_URL}/Literature/articlelist"},
            )
            if resp.status_code != 200 or not resp.content.startswith(b"%PDF"):
                raise ScholarBridgeError(
                    ErrorCode.FULLTEXT_UNAVAILABLE,
                    "该文献在国家哲社科中心需登录个人读者账号后下载 PDF，或当前链接暂不可直下。",
                    action_hint="您可以优先使用 `--provider cnki`（校园网权限）或 `--provider cas` 获取全文。",
                )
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
                notice="已下载国家哲社科中心免费 PDF。",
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
            notice="已下载国家哲社科中心免费 PDF 并自动转换为结构化 Markdown。",
        )
