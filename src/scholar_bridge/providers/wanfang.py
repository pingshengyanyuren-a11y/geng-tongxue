"""万方数据知识服务平台（Wanfang Data）校园门户自适应数据源插件。

与知网（CNKI）共享 `scholar_bridge.core` 中的全部浏览器持久化 CDP 会话、校园门户/CARSI/WebVPN
动态路由兼容、安全门禁挂起保护、礼貌下载配额熔断、国标引文格式化与 PDF 转 Markdown 流水线。
重点补齐知网未独家收录的部分高校博硕士学位论文、学术会议及国家/行业标准文献。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shutil
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup, Tag
from playwright.async_api import BrowserContext, Page

from campus_auth.broker import CampusAuthBroker
from campus_auth.models import CampusAuthError
from scholar_bridge.core.auth import (
    PROVIDER_PORTAL_SPECS,
    build_bookmark_from_page,
    get_provider_auth_status,
    sniff_provider_tab,
)
from scholar_bridge.core.browser import (
    assert_page_clear_of_gates,
    connect_profile_browser,
    download_file_via_action,
    map_campus_auth_error,
    resolve_portal_url,
)
from scholar_bridge.core.config import get_default_papers_cache_dir, load_profile_session, save_profile_session
from scholar_bridge.core.converter import (
    convert_pdf_to_markdown,
    extract_markdown_outline,
    sanitize_filename,
)
from scholar_bridge.core.models import (
    AuthStatus,
    CitationNetwork,
    DocType,
    ErrorCode,
    FulltextResult,
    ScholarBridgeError,
    SearchQuery,
    SearchResultPage,
    UnifiedPaper,
)
from scholar_bridge.core.ranking import enrich_quality_tags
from scholar_bridge.providers.base import BaseProvider


def _map_wanfang_doc_type(type_text: str, url: str = "") -> DocType:
    """将万方文献类型标签或路径映射为统一 DocType。"""
    combined = f"{type_text} {url}".lower()
    if "博士" in combined:
        return DocType.THESIS_PHD
    if "硕士" in combined:
        return DocType.THESIS_MASTER
    if "学位" in combined or "/thesis" in combined:
        return DocType.THESIS
    if "会议" in combined or "/conference" in combined:
        return DocType.CONFERENCE
    if "标准" in combined or "/standard" in combined:
        return DocType.STANDARD
    return DocType.JOURNAL


def _extract_wanfang_id(card: Tag | None, detail_url: str) -> str:
    """从万方详情 URL 或卡片属性中提取稳定 native_id（如 periodical_jsjxb202501002）。"""
    if detail_url:
        parsed = urlparse(detail_url)
        segments = [seg for seg in parsed.path.split("/") if seg]
        if len(segments) >= 2 and segments[-2] in ("periodical", "thesis", "conference", "standard", "patent"):
            return f"{segments[-2]}_{segments[-1]}"
        if segments:
            return segments[-1]
    if card is not None:
        data_id = card.get("data-id") or card.get("id")
        if isinstance(data_id, str) and data_id.strip():
            return data_id.strip()
    return f"wf_{abs(hash(detail_url)) % 100000000}"


def parse_wanfang_search_html(html_content: str, base_page_url: str) -> tuple[list[UnifiedPaper], int]:
    """纯函数：解析万方数据检索结果列表 HTML，返回 (UnifiedPaper 列表, 总命中条数)。"""
    soup = BeautifulSoup(html_content, "lxml")

    total_found = 0
    total_el = soup.select_one(".search-num span, .total-count, .result-num em, .total-records")
    if total_el:
        digits = re.sub(r"[^\d]", "", total_el.get_text(strip=True))
        if digits:
            total_found = int(digits)

    cards = soup.select("div.normal-list, div.list-item, .search-result-list .item")
    papers: list[UnifiedPaper] = []

    for card in cards:
        title_el = card.select_one(".title-area a, a.title, .title")
        if title_el is None:
            continue

        type_badge = card.select_one(".essay-type, .doc-type")
        type_str = type_badge.get_text(strip=True) if type_badge else ""

        # 提取干净标题（排除前缀类型角标如 [期刊论文]）
        raw_title = re.sub(r"\s+", " ", title_el.get_text(" ", strip=True))
        title = re.sub(r"^\[[^\]]{2,8}\]\s*", "", raw_title).strip()
        if not title:
            continue

        href = str(title_el.get("href") or "")
        if not href:
            inner_a = card.select_one("a[href*='/periodical/'], a[href*='/thesis/'], a[href*='/conference/']")
            if inner_a:
                href = str(inner_a.get("href") or "")
        detail_url = resolve_portal_url(base_page_url, href)
        native_id = _extract_wanfang_id(card, detail_url)
        doc_type = _map_wanfang_doc_type(type_str or raw_title, detail_url)

        authors = [
            a.get_text(strip=True)
            for a in card.select(".author-area a, .authors a, .author span")
            if a.get_text(strip=True)
        ]
        authors = list(dict.fromkeys(authors))

        venue_el = card.select_one(".periodical-title, .source-name, .degree-unit, .conference-title")
        venue = venue_el.get_text(" ", strip=True) if venue_el else ""

        card_text = card.get_text(" ", strip=True)
        ym = re.search(r"\b(19\d{2}|20\d{2})\b", card_text)
        year = int(ym.group(1)) if ym else None

        abs_el = card.select_one(".abstract-area, .summary, .abstract")
        abstract = re.sub(r"^摘要[:：]\s*", "", abs_el.get_text(" ", strip=True)) if abs_el else ""

        raw_tags = [
            sp.get_text(strip=True)
            for sp in card.select(".collect-list span, .core-tag, .medal-list span")
            if sp.get_text(strip=True)
        ]
        # 万方常用英文缩写映射（ISTIC -> 中国科技核心, PKU -> 北大核心）
        normalized_raw = ["北大核心" if t.upper() == "PKU" else ("中国科技核心" if t.upper() in ("ISTIC", "CSTPCD") else t) for t in raw_tags]
        quality_tags = enrich_quality_tags(venue, normalized_raw)

        has_dl = bool(card.select_one(".download-btn, a:-soup-contains('下载'), span:-soup-contains('下载')"))

        papers.append(
            UnifiedPaper(
                uri=f"wanfang:{native_id}",
                provider="wanfang",
                native_id=native_id,
                title=title,
                authors=authors,
                venue=venue,
                year=year,
                doc_type=doc_type,
                abstract=abstract,
                quality_tags=quality_tags,
                url=detail_url,
                has_pdf_fulltext=has_dl,
            )
        )

    if total_found == 0 and papers:
        total_found = len(papers)
    return papers, total_found


def parse_wanfang_detail_html(
    html_content: str,
    page_url: str,
    fallback_paper: UnifiedPaper | None = None,
) -> UnifiedPaper:
    """纯函数：解析万方数据文献详情页 HTML。"""
    soup = BeautifulSoup(html_content, "lxml")

    title_el = soup.select_one(".detailTitleCN, h1.title, .article-title")
    title = title_el.get_text(" ", strip=True) if title_el else (fallback_paper.title if fallback_paper else "未知标题")

    authors = [
        a.get_text(strip=True)
        for a in soup.select(".author-detail a, .authors-box a, .author a")
        if a.get_text(strip=True)
    ] or (list(fallback_paper.authors) if fallback_paper else [])

    institutions = [
        el.get_text(" ", strip=True)
        for el in soup.select(".organization-list a, .unit-name a, .org a")
        if el.get_text(strip=True)
    ]

    abs_el = soup.select_one(".summary-box .text, .abstract-box, .summary")
    abstract = re.sub(r"^摘要[:：]\s*", "", abs_el.get_text(" ", strip=True)) if abs_el else (fallback_paper.abstract if fallback_paper else "")

    keywords = [
        a.get_text(strip=True).strip(";；,， ")
        for a in soup.select(".keyword-box a, .keywords a")
        if a.get_text(strip=True)
    ]

    venue_el = soup.select_one(".periodical-box a, .journal-name a, .school-name a")
    venue = venue_el.get_text(" ", strip=True) if venue_el else (fallback_paper.venue if fallback_paper else "")

    doi = fallback_paper.doi if fallback_paper else ""
    year = fallback_paper.year if fallback_paper else None
    pages = fallback_paper.pages if fallback_paper else ""

    for row in soup.select(".info-list li, .detail-info-row, .item-row"):
        txt = re.sub(r"\s+", " ", row.get_text(" ", strip=True))
        if "DOI" in txt.upper():
            m_doi = re.search(r"(10\.\d{4,9}/[^\s]+)", txt)
            if m_doi:
                doi = m_doi.group(1).rstrip(".")
        elif ("年，卷(期)" in txt or "发表时间" in txt or "学位年度" in txt) and not year:
            ym = re.search(r"(19\d{2}|20\d{2})", txt)
            if ym:
                year = int(ym.group(1))
        elif "页码" in txt and not pages:
            pm = re.search(r"(\d+(?:-\d+)?)", txt)
            if pm:
                pages = pm.group(1)

    raw_tags = list(fallback_paper.quality_tags) if fallback_paper else []
    for sp in soup.select(".collect-list span, .core-tag"):
        t = sp.get_text(strip=True)
        if t:
            raw_tags.append("北大核心" if t.upper() == "PKU" else ("中国科技核心" if t.upper() == "ISTIC" else t))

    native_id = fallback_paper.native_id if fallback_paper else _extract_wanfang_id(None, page_url)
    doc_type = fallback_paper.doc_type if fallback_paper else _map_wanfang_doc_type("", page_url)
    has_pdf = bool(soup.select_one("button:-soup-contains('下载'), a:-soup-contains('下载全文'), .download-btn"))

    return UnifiedPaper(
        uri=f"wanfang:{native_id}",
        provider="wanfang",
        native_id=native_id,
        title=title,
        authors=list(dict.fromkeys(authors)),
        institutions=list(dict.fromkeys(institutions)),
        venue=venue,
        year=year,
        doc_type=doc_type,
        pages=pages,
        doi=doi,
        abstract=abstract,
        keywords=list(dict.fromkeys(keywords)),
        quality_tags=enrich_quality_tags(venue, raw_tags),
        url=page_url,
        has_pdf_fulltext=has_pdf,
    )


class WanfangProvider(BaseProvider):
    """万方数据（Wanfang Data）校园门户数据源插件。"""

    provider_id = "wanfang"
    display_name = "万方数据知识服务平台 (Wanfang Data)"
    requires_browser_auth = True

    async def check_auth(self) -> AuthStatus:
        """检查万方数据门户连接与机构权限状态。"""
        return await get_provider_auth_status(profile_name=self.profile_name, provider=self.provider_id)

    def _build_direct_detail_url(self, native_id: str, active_origin: str) -> str:
        """在原生域名下按 native_id（如 periodical_xxx）构造详情链接。"""
        if "_" in native_id and (not active_origin or "wanfangdata.com.cn" in active_origin.lower()):
            kind, item_id = native_id.split("_", 1)
            if kind in ("periodical", "thesis", "conference", "standard"):
                return f"https://d.wanfangdata.com.cn/{kind}/{item_id}"
        return ""

    async def _acquire_working_page(self, context: BrowserContext) -> tuple[Page, str]:
        """获取或通过独立认证底座 `CampusAuthBroker` 自动 JIT 单点登录解锁万方数据标签页。"""
        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        broker = CampusAuthBroker(profile_name=self.profile_name)
        passport = broker.load_state()

        existing_page, inst = await sniff_provider_tab(context, provider=self.provider_id)
        if existing_page is not None and (inst or (saved_bm and saved_bm.access_mode == "webvpn")):
            await assert_page_clear_of_gates(existing_page)
            bm = build_bookmark_from_page(
                existing_page.url,
                inst or (saved_bm.institution_name if saved_bm else ""),
                provider=self.provider_id,
            )
            state.bookmarks[self.provider_id] = bm
            save_profile_session(state)
            return existing_page, bm.entry_url

        if passport.university and passport.university.idp_entity_id:
            try:
                unlocked_page = await broker.ensure_resource_unlocked(context, "wanfang")
                await assert_page_clear_of_gates(unlocked_page)
                bm = build_bookmark_from_page(
                    unlocked_page.url,
                    passport.university.name_zh,
                    provider=self.provider_id,
                )
                state.bookmarks[self.provider_id] = bm
                save_profile_session(state)
                return unlocked_page, bm.entry_url
            except CampusAuthError as err:
                raise map_campus_auth_error(err) from err

        default_entry = (
            saved_bm.entry_url if saved_bm and saved_bm.entry_url else PROVIDER_PORTAL_SPECS["wanfang"]["direct_url"]
        )
        page = await context.new_page()
        await page.goto(default_entry, wait_until="domcontentloaded", timeout=30000)
        await assert_page_clear_of_gates(page)
        bm = build_bookmark_from_page(page.url, "", provider=self.provider_id)
        state.bookmarks[self.provider_id] = bm
        save_profile_session(state)
        return page, bm.entry_url

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """在浏览器上下文中执行万方数据检索并自动缓存元数据。"""
        await self.rate_limiter.wait_before_request(self.provider_id)

        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        start_url = saved_bm.entry_url if saved_bm and saved_bm.entry_url else PROVIDER_PORTAL_SPECS["wanfang"]["direct_url"]

        async with connect_profile_browser(
            profile_name=self.profile_name,
            auto_launch=True,
            start_url=start_url,
        ) as (_, context, _):
            page, _ = await self._acquire_working_page(context)
            host = (urlparse(page.url).hostname or "").lower()

            # 若为官方原生域名，可直接跳转 s.wanfangdata.com.cn 检索页；WebVPN 下则通过搜索框提交
            if not host or "wanfangdata.com.cn" in host:
                search_url = f"https://s.wanfangdata.com.cn/paper?q={quote(query.query.strip())}&p={query.page}"
                await page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
            else:
                inp = page.locator("input#search-input, input.search-input, input[type='text']").first
                await inp.click()
                await inp.fill(query.query.strip())
                await inp.press("Enter")
                await page.wait_for_load_state("domcontentloaded", timeout=20000)

            await assert_page_clear_of_gates(page)
            try:
                await page.wait_for_selector("div.normal-list, div.list-item, .no-result", timeout=15000)
            except Exception:
                await assert_page_clear_of_gates(page)

            html = await page.content()
            papers, total_found = parse_wanfang_search_html(html, base_page_url=page.url)

        filtered: list[UnifiedPaper] = []
        core_markers = {"北大核心", "CSSCI", "CSCD", "EI", "SCI", "中国科技核心", "CCF-T1中文", "CCF-T2中文"}
        for p in papers:
            if query.year_start and p.year and p.year < query.year_start:
                continue
            if query.year_end and p.year and p.year > query.year_end:
                continue
            if query.author and not any(query.author.lower() in a.lower() for a in p.authors):
                continue
            if query.venue and query.venue.lower() not in p.venue.lower():
                continue
            if query.doc_types and p.doc_type not in query.doc_types:
                if not (DocType.THESIS in query.doc_types and p.doc_type in (DocType.THESIS_MASTER, DocType.THESIS_PHD)):
                    continue
            if query.core_only and p.quality_tags and not (set(p.quality_tags) & core_markers):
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
        """获取万方单篇文献详情。"""
        uri = f"wanfang:{native_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        target_url = (
            cached.url
            if cached and cached.url
            else self._build_direct_detail_url(native_id, saved_bm.active_origin if saved_bm else "")
        )
        if not target_url:
            raise ScholarBridgeError(
                ErrorCode.NOT_FOUND,
                f"未找到万方文献 `{uri}` 的详情链接缓存。",
                action_hint="请先使用 `acad search <关键词> --provider wanfang` 检索以缓存链接。",
            )

        await self.rate_limiter.wait_before_request(self.provider_id)
        async with connect_profile_browser(profile_name=self.profile_name, auto_launch=True) as (_, context, _):
            page = await context.new_page()
            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
                await assert_page_clear_of_gates(page)
                await asyncio.sleep(1.5)
                html = await page.content()
                paper = parse_wanfang_detail_html(html, page_url=page.url, fallback_paper=cached)
                self.cache_db.upsert_paper(paper)
                return paper
            finally:
                await page.close()

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """获取万方文献引文信息。"""
        paper = await self.get_detail(native_id, refresh=False)
        return CitationNetwork(source_uri=paper.uri, source_title=paper.title)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """通过校园门户会话下载万方 PDF 并自动转为结构化 Markdown。"""
        uri = f"wanfang:{native_id}"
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
                p_cached = self.cache_db.get_paper(uri)
                return FulltextResult(
                    uri=uri,
                    title=p_cached.title if p_cached else dst_md.stem,
                    extraction_mode="cached",
                    markdown_path=str(dst_md),
                    raw_file_path=cached_rec[2],
                    char_count=len(md_text),
                    line_count=len(md_text.splitlines()),
                    outline=extract_markdown_outline(md_text),
                    preview=md_text[:600],
                    notice="已直接复用本地缓存的万方全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        paper = await self.get_detail(native_id, refresh=False)
        if not paper.url:
            raise ScholarBridgeError(ErrorCode.NOT_FOUND, f"缺少万方文献 `{uri}` 的详情页地址。")

        await self.rate_limiter.wait_before_request(self.provider_id)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_stem = f"{sanitize_filename(paper.title)}_wf_{native_id[-12:]}"

        async with connect_profile_browser(profile_name=self.profile_name, auto_launch=True) as (_, context, _):
            page = await context.new_page()
            try:
                await page.goto(paper.url, wait_until="domcontentloaded", timeout=25000)
                await assert_page_clear_of_gates(page)
                dl_btn = page.locator("button:has-text('下载'), a:has-text('下载全文'), .download-btn").first
                if await dl_btn.count() == 0:
                    raise ScholarBridgeError(
                        ErrorCode.FULLTEXT_UNAVAILABLE,
                        f"未在万方详情页找到《{paper.title}》的全文下载按钮。",
                        action_hint="请检查当前校园图书馆账号是否已登录万方数据。",
                    )
                downloaded_pdf = await download_file_via_action(
                    context=context,
                    page=page,
                    trigger_coro=lambda: dl_btn.click(),
                    dest_dir=cache_archive_dir,
                    filename_stem=safe_stem,
                )
            finally:
                await page.close()

        self.rate_limiter.record_download(self.provider_id)
        out_pdf = output_dir / downloaded_pdf.name
        if downloaded_pdf.resolve() != out_pdf.resolve():
            shutil.copy2(downloaded_pdf, out_pdf)

        if prefer_format == "pdf":
            self.cache_db.save_fulltext_record(uri, "pdf_converted", None, str(downloaded_pdf))
            return FulltextResult(
                uri=uri,
                title=paper.title,
                extraction_mode="pdf_converted",
                raw_file_path=str(out_pdf),
                notice="已下载万方原始 PDF 文件。",
            )

        md_text = convert_pdf_to_markdown(downloaded_pdf, paper=paper)
        cached_md = cache_archive_dir / f"{safe_stem}.md"
        out_md = output_dir / f"{safe_stem}.md"
        cached_md.write_text(md_text, encoding="utf-8")
        if cached_md.resolve() != out_md.resolve():
            shutil.copy2(cached_md, out_md)

        self.cache_db.save_fulltext_record(uri, "pdf_converted", str(cached_md), str(downloaded_pdf))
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
            notice="已下载万方 PDF 并自动转换为结构化 Markdown。",
        )
