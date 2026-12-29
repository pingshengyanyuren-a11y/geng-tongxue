"""中国知网（CNKI）平台插件实现（Phase 1 核心数据源）。

本模块严格遵守“新模块只写平台特有逻辑”规范：
- 仅包含知网 KNS8S 检索页、KCMS2 详情页、引文区及 KXReader HTML 在线阅读页的交互与解析逻辑；
- 浏览器持久化 CDP 会话、校园 WebVPN 兼容、安全验证挂起保护、礼貌限流配额、
  引文国标格式化、HTML/PDF 转 Markdown 清洗及 SQLite 缓存全部复用 `scholar_bridge.core`。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shutil
from urllib.parse import parse_qs, urlencode, urlparse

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
    convert_academic_html_to_markdown,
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
    SortOrder,
    UnifiedPaper,
)
from scholar_bridge.core.ranking import enrich_quality_tags
from scholar_bridge.providers.base import BaseProvider


def _clean_cnki_title(raw_text: str) -> tuple[str, list[str]]:
    """清理由知网角标（如“网络首发”“增强出版”）污染的标题文本，并提取附加标签。"""
    extra_badges: list[str] = []
    text = re.sub(r"\s+", " ", raw_text).strip()
    for badge in ("网络首发", "增强出版", "优先出版", "撤稿"):
        if text.endswith(badge):
            text = text[: -len(badge)].strip()
            extra_badges.append(badge)
        elif text.startswith(badge):
            text = text[len(badge) :].strip()
            extra_badges.append(badge)
    return text, extra_badges


def _map_cnki_doc_type(label: str, dbcode: str = "") -> DocType:
    """将知网列表或库代码映射为全局统一 DocType。"""
    txt = f"{label} {dbcode}".upper()
    if "博士" in txt or "CDFD" in txt:
        return DocType.THESIS_PHD
    if "硕士" in txt or "CMFD" in txt:
        return DocType.THESIS_MASTER
    if "学位" in txt or "CDMD" in txt:
        return DocType.THESIS
    if "会议" in txt or "CIPD" in txt or "CPFD" in txt:
        return DocType.CONFERENCE
    if "报纸" in txt or "CCND" in txt:
        return DocType.NEWSPAPER
    if "标准" in txt or "CISD" in txt or "SCSD" in txt:
        return DocType.STANDARD
    if "图书" in txt or "专著" in txt:
        return DocType.BOOK
    return DocType.JOURNAL


def _extract_native_id_from_row_or_url(tr: Tag | None, detail_url: str) -> str:
    """从知网检索结果行或详情页链接中提取稳定唯一 native_id（优先采用 dbname:filename）。"""
    dbname = ""
    filename = ""

    if tr is not None:
        # 1. 尝试从行复选框 value="CJFDLAST2024!JSJX202405001!1!..." 提取
        cb = tr.select_one("input.cbItem, input[type='checkbox'][value*='!']")
        if cb and isinstance(cb.get("value"), str):
            parts = [p.strip() for p in str(cb["value"]).split("!") if p.strip()]
            if len(parts) >= 2:
                dbname, filename = parts[0], parts[1]

        # 2. 尝试从收藏/导出按钮 data-dbname / data-filename 提取
        if not filename:
            el_with_fn = tr.select_one("[data-filename]")
            if el_with_fn:
                filename = str(el_with_fn.get("data-filename") or "").strip()
                dbname = str(el_with_fn.get("data-dbname") or "").strip()

    # 3. 尝试从详情 URL 查询参数提取
    if not filename and detail_url:
        parsed = urlparse(detail_url)
        qs = parse_qs(parsed.query)
        filename = (qs.get("filename") or qs.get("FileName") or [""])[0].strip()
        dbname = (qs.get("dbname") or qs.get("DbName") or qs.get("dbcode") or qs.get("DbCode") or [""])[0].strip()
        if not filename and "v" in qs and qs["v"]:
            # 新版 KCMS2 加密参数 v，截取安全标识并结合缓存 URL 定位
            v_token = re.sub(r"[^a-zA-Z0-9_-]", "", qs["v"][0])[:36]
            if v_token:
                return f"v_{v_token}"

    if dbname and filename:
        return f"{dbname}:{filename}"
    if filename:
        return filename
    fallback = re.sub(r"[^a-zA-Z0-9]", "", detail_url)[-24:] or "unknown"
    return f"url_{fallback}"


def _parse_int_safely(raw: str) -> int:
    """安全解析被引频次或下载频次数字。"""
    digits = re.sub(r"[^\d]", "", raw or "")
    return int(digits) if digits else 0


def parse_cnki_search_results_html(html_content: str, base_page_url: str) -> tuple[list[UnifiedPaper], int]:
    """纯函数：解析知网 KNS8S 检索结果列表 HTML，返回 (文献列表, 总命中条数)。"""
    soup = BeautifulSoup(html_content, "lxml")

    total_found = 0
    pager_count = soup.select_one(".pagerTitleCell em, span.pagerTitleCell em, .total-num em")
    if pager_count:
        total_found = _parse_int_safely(pager_count.get_text(strip=True))

    rows = soup.select("table.result-table-list tbody tr")
    if not rows:
        rows = soup.select(".grid-table-content table tbody tr")

    papers: list[UnifiedPaper] = []
    for tr in rows:
        title_link = tr.select_one("td.name a.fz14, td.name a")
        if title_link is None:
            continue

        # 剥离角标节点再取干净标题
        raw_badges: list[str] = []
        for badge_span in title_link.select("span.mark, span.network-first, i"):
            b_txt = badge_span.get_text(strip=True)
            if b_txt:
                raw_badges.append(b_txt)
            badge_span.extract()

        title_clean, suffix_badges = _clean_cnki_title(title_link.get_text(" ", strip=True))
        raw_badges.extend(suffix_badges)
        if not title_clean:
            continue

        href = str(title_link.get("href") or "")
        detail_url = resolve_portal_url(base_page_url, href)
        native_id = _extract_native_id_from_row_or_url(tr, detail_url)

        # 作者列表（优先匹配 2026 新版 a.KnowledgeNetLink，排除“显示全部作者”展开按钮）
        author_td = tr.select_one("td.author")
        authors: list[str] = []
        if author_td:
            author_links = [
                a.get_text(strip=True)
                for a in author_td.select("a.KnowledgeNetLink, a")
                if a.get_text(strip=True) and "显示全部" not in a.get_text(strip=True)
            ]
            # 去重保序
            authors = list(dict.fromkeys(author_links))
            if not authors:
                authors = [
                    x.strip()
                    for x in re.split(r"[;；,，\s]+", author_td.get_text(" ", strip=True))
                    if x.strip() and "显示全部" not in x
                ]

        # 来源（期刊或高校）
        source_td = tr.select_one("td.source")
        if source_td:
            src_a = source_td.select_one("p a, a")
            venue = src_a.get_text(" ", strip=True) if src_a else source_td.get_text(" ", strip=True)
        else:
            venue = ""

        # 发表日期与年份
        date_td = tr.select_one("td.date")
        pub_date = date_td.get_text(strip=True) if date_td else ""
        year_match = re.search(r"(19\d{2}|20\d{2})", pub_date)
        year = int(year_match.group(1)) if year_match else None

        # 文献类型
        data_td = tr.select_one("td.data")
        type_label = data_td.get_text(strip=True) if data_td else ""
        doc_type = _map_cnki_doc_type(type_label, native_id)
        degree_level = "博士" if doc_type == DocType.THESIS_PHD else ("硕士" if doc_type == DocType.THESIS_MASTER else "")

        # 被引与下载频次
        quote_td = tr.select_one("td.quote")
        download_td = tr.select_one("td.download")
        cited_count = _parse_int_safely(quote_td.get_text(strip=True)) if quote_td else 0
        download_count = _parse_int_safely(download_td.get_text(strip=True)) if download_td else 0

        # 操作区 HTML 阅读与下载可用性
        oper_td = tr.select_one("td.operat")
        html_reader_url = ""
        pdf_dl_url = ""
        if oper_td:
            html_btn = oper_td.select_one("a.icon-html, a[title*='HTML阅读'], a[class*='html']")
            if html_btn and html_btn.get("href"):
                html_reader_url = resolve_portal_url(base_page_url, str(html_btn.get("href")))
            dl_btn = oper_td.select_one("a.icon-download, a.downloadlink, a[title*='下载']")
            if dl_btn and dl_btn.get("href"):
                pdf_dl_url = resolve_portal_url(base_page_url, str(dl_btn.get("href")))

        quality_tags = enrich_quality_tags(venue, raw_badges)

        papers.append(
            UnifiedPaper(
                uri=f"cnki:{native_id}",
                provider="cnki",
                native_id=native_id,
                title=title_clean,
                authors=authors,
                venue=venue,
                year=year,
                publish_date=pub_date,
                doc_type=doc_type,
                degree_level=degree_level,
                cited_count=cited_count,
                download_count=download_count,
                quality_tags=quality_tags,
                url=detail_url,
                html_reader_url=html_reader_url,
                pdf_download_url=pdf_dl_url,
                has_html_fulltext=bool(html_reader_url),
                has_pdf_fulltext=bool(pdf_dl_url),
            )
        )

    if total_found == 0 and papers:
        total_found = len(papers)
    return papers, total_found


def parse_cnki_detail_html(
    html_content: str,
    page_url: str,
    fallback_paper: UnifiedPaper | None = None,
) -> UnifiedPaper:
    """纯函数：解析知网 KCMS2 文献详情页 HTML，提取完整摘要、核心期刊徽标、DOI、基金与全文通道链接。"""
    soup = BeautifulSoup(html_content, "lxml")

    # 1. 标题与收录等级徽标提取
    raw_tags: list[str] = list(fallback_paper.quality_tags) if fallback_paper else []
    tit_el = soup.select_one(".wx-tit h1, h1")
    title = fallback_paper.title if fallback_paper else ""
    if tit_el:
        tit_clone = BeautifulSoup(str(tit_el), "lxml")
        for sp in tit_clone.select("span"):
            sp_txt = sp.get_text(strip=True)
            if sp_txt:
                raw_tags.append(sp_txt)
            sp.extract()
        parsed_title, extra_b = _clean_cnki_title(tit_clone.get_text(" ", strip=True))
        if parsed_title:
            title = parsed_title
        raw_tags.extend(extra_b)

    # 收集详情页期刊级别徽标（如北大核心、CSSCI、CSCD、EI、SCI）
    for badge_el in soup.select(
        ".wx-tit .tag-box span, .sourinfo .journal-type span, .top-tip span, a.type, .head-tag span"
    ):
        txt = badge_el.get_text(strip=True)
        if txt and len(txt) <= 16:
            raw_tags.append(txt)

    # 2. 作者与机构提取
    authors: list[str] = []
    institutions: list[str] = []
    author_blocks = soup.select("h3.author")
    if author_blocks:
        # 第一个 h3.author 通常是作者列表，第二个 h3.author 通常是机构列表
        first_links = [
            re.sub(r"\d+$", "", a.get_text(strip=True)).strip()
            for a in author_blocks[0].select("a")
            if a.get_text(strip=True)
        ]
        authors = [a for a in first_links if a]
        if len(author_blocks) >= 2:
            inst_links = [a.get_text(" ", strip=True) for a in author_blocks[1].select("a") if a.get_text(strip=True)]
            institutions = [re.sub(r"^\d+\.?\s*", "", i).strip() for i in inst_links if i]
    if not authors and fallback_paper:
        authors = list(fallback_paper.authors)

    for org_el in soup.select(".orgn span a, .author-org a"):
        org_txt = re.sub(r"^\d+\.?\s*", "", org_el.get_text(" ", strip=True)).strip()
        if org_txt and org_txt not in institutions:
            institutions.append(org_txt)

    # 3. 摘要、关键词、基金资助提取
    abstract_el = soup.select_one("#ChDivSummary, .abstract-text, span.abstract-text")
    abstract = abstract_el.get_text(" ", strip=True) if abstract_el else (fallback_paper.abstract if fallback_paper else "")

    keywords: list[str] = []
    for kw_el in soup.select("p.keywords a, .keywords a"):
        kw = kw_el.get_text(" ", strip=True).strip(";；,， ")
        if kw and kw not in keywords:
            keywords.append(kw)

    funds: list[str] = []
    for fund_el in soup.select("p.funds a, p.funds span"):
        f_txt = fund_el.get_text(" ", strip=True).strip(";； ")
        if f_txt and f_txt not in funds:
            funds.append(f_txt)

    # 4. 结构化字段行扫描（DOI、页码、导师、专辑等）
    doi = fallback_paper.doi if fallback_paper else ""
    pages = fallback_paper.pages if fallback_paper else ""
    tutor = fallback_paper.tutor if fallback_paper else ""
    degree_level = fallback_paper.degree_level if fallback_paper else ""

    for row in soup.select(".row, li.top-space"):
        label_el = row.select_one("span.rowtit")
        if not label_el:
            continue
        label = label_el.get_text(strip=True)
        val_el = label_el.find_next_sibling(["p", "span", "div", "a"])
        val = val_el.get_text(" ", strip=True) if val_el else row.get_text(" ", strip=True).replace(label, "", 1).strip()
        if "DOI" in label.upper():
            doi = val.strip()
        elif "页码" in label:
            pages = val.strip()
        elif "导师" in label:
            tutor = val.strip(";； ")
        elif "学科专业" in label and not degree_level:
            pass

    # 5. 来源信息提取（兼容 2026 新版 .top-tip > a.publication-name + 页码 span 以及旧版 .sourinfo）
    venue = fallback_paper.venue if fallback_paper else ""
    year = fallback_paper.year if fallback_paper else None
    volume = fallback_paper.volume if fallback_paper else ""
    issue = fallback_paper.issue if fallback_paper else ""
    issn = fallback_paper.issn_or_cn if fallback_paper else ""

    sour_title = soup.select_one(
        ".top-tip a.publication-name, .sourinfo p.title a, .sourinfo .title, .top-tip a"
    )
    if sour_title and sour_title.get_text(strip=True):
        venue = sour_title.get_text(" ", strip=True)

    # 2026 新版详情页在 .top-tip > span 中直接给出页码，如 ": 72-75+86"
    if not pages:
        for tip_span in soup.select(".top-tip span"):
            sp_txt = tip_span.get_text(" ", strip=True).lstrip(":： ").strip()
            if re.fullmatch(r"\d+(?:-\d+)?(?:\+\d+)?", sp_txt):
                pages = sp_txt
                break

    sour_text = ""
    sour_box = soup.select_one(".top-tip, .sourinfo")
    if sour_box:
        sour_text = sour_box.get_text(" ", strip=True)
        # 匹配类似 2026 ,32 (11) 或 2024, 47(05) 或 2024 (05)
        ym = re.search(r"(19\d{2}|20\d{2})\s*[,，年]?\s*(\d+)?\s*\(\s*([0-9A-Za-z]+)\s*\)", sour_text)
        if ym:
            year = int(ym.group(1))
            if ym.group(2):
                volume = ym.group(2)
            issue = ym.group(3)
        elif not year:
            y_only = re.search(r"(19\d{2}|20\d{2})", sour_text)
            if y_only:
                year = int(y_only.group(1))
        issn_m = re.search(r"ISSN[:：\s]*([0-9]{4}-[0-9]{3}[0-9Xx])", sour_text)
        if issn_m:
            issn = issn_m.group(1)

    # 6. 识别文献类型与 native_id
    dbcode_input = soup.select_one("#paramdbcode, input[name='dbcode']")
    filename_input = soup.select_one("#paramfilename, input[name='filename']")
    dbcode_val = str(dbcode_input.get("value") or "").strip() if dbcode_input else ""
    fn_val = str(filename_input.get("value") or "").strip() if filename_input else ""

    if fallback_paper and fallback_paper.native_id:
        native_id = fallback_paper.native_id
    elif dbcode_val and fn_val:
        native_id = f"{dbcode_val}:{fn_val}"
    else:
        native_id = _extract_native_id_from_row_or_url(None, page_url)

    doc_type = fallback_paper.doc_type if fallback_paper else _map_cnki_doc_type(sour_text, dbcode_val or native_id)
    if tutor and doc_type == DocType.JOURNAL:
        doc_type = DocType.THESIS

    # 7. 全文获取按钮通道检测（兼容 2026 新版 ul.operate-btn > li.btn-html > a 与旧版 #onlineRead）
    html_btn = soup.select_one(
        "li.btn-html > a, #onlineRead, a.btn-html, #DownLoadParts a[href*='KXReader'], a:-soup-contains('HTML阅读')"
    )
    pdf_btn = soup.select_one(
        "li.btn-dlpdf > a#pdfDown, #pdfDown, a.btn-dlpdf, a[name='pdfDown'], #DownLoadParts a:-soup-contains('PDF下载')"
    )
    caj_btn = soup.select_one(
        "li.btn-dlcaj > a#cajDown, #cajDown, a.btn-dlcaj, a[name='cajDown'], #DownLoadParts a:-soup-contains('CAJ下载')"
    )

    html_reader_url = (
        resolve_portal_url(page_url, str(html_btn.get("href") or ""))
        if html_btn and html_btn.get("href")
        else (fallback_paper.html_reader_url if fallback_paper else "")
    )
    pdf_dl_url = (
        resolve_portal_url(page_url, str(pdf_btn.get("href") or ""))
        if pdf_btn and pdf_btn.get("href")
        else (fallback_paper.pdf_download_url if fallback_paper else "")
    )
    caj_dl_url = (
        resolve_portal_url(page_url, str(caj_btn.get("href") or ""))
        if caj_btn and caj_btn.get("href")
        else ""
    )

    has_html = bool(html_btn is not None or html_reader_url)
    has_pdf = bool(pdf_btn is not None or pdf_dl_url)
    has_caj_only = bool(caj_btn is not None and not has_html and not has_pdf)

    quality_tags = enrich_quality_tags(venue, raw_tags)

    return UnifiedPaper(
        uri=f"cnki:{native_id}",
        provider="cnki",
        native_id=native_id,
        title=title or "未知标题",
        authors=authors,
        institutions=institutions,
        venue=venue,
        year=year,
        publish_date=fallback_paper.publish_date if fallback_paper else (str(year) if year else ""),
        doc_type=doc_type,
        degree_level=degree_level,
        tutor=tutor,
        volume=volume,
        issue=issue,
        pages=pages,
        doi=doi,
        issn_or_cn=issn,
        abstract=abstract,
        keywords=keywords,
        funds=funds,
        cited_count=fallback_paper.cited_count if fallback_paper else 0,
        download_count=fallback_paper.download_count if fallback_paper else 0,
        quality_tags=quality_tags,
        url=page_url,
        html_reader_url=html_reader_url,
        pdf_download_url=pdf_dl_url,
        caj_download_url=caj_dl_url,
        has_html_fulltext=has_html,
        has_pdf_fulltext=has_pdf,
        has_caj_only=has_caj_only,
    )


def parse_cnki_citation_items_html(
    html_content: str,
    base_page_url: str,
    limit: int = 15,
) -> tuple[list[UnifiedPaper], list[UnifiedPaper]]:
    """纯函数：从知网详情页引文区域解析参考文献（references）与引证文献（cited_by）。"""
    soup = BeautifulSoup(html_content, "lxml")

    def _parse_li_list(items: list[Tag]) -> list[UnifiedPaper]:
        parsed_list: list[UnifiedPaper] = []
        for idx, li in enumerate(items[:limit], start=1):
            raw_txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True))
            raw_txt = re.sub(r"^\[\d+\]\s*", "", raw_txt).strip()
            if not raw_txt:
                continue
            link = li.select_one("a[href]")
            href = resolve_portal_url(base_page_url, str(link.get("href") or "")) if link else ""
            title_txt = link.get_text(" ", strip=True) if link else raw_txt[:80]
            native_id = _extract_native_id_from_row_or_url(None, href) if href else f"ref_{idx}_{ abs(hash(raw_txt)) % 1000000 }"
            ym = re.search(r"\b(19\d{2}|20\d{2})\b", raw_txt)
            year = int(ym.group(1)) if ym else None
            parsed_list.append(
                UnifiedPaper(
                    uri=f"cnki:{native_id}",
                    provider="cnki",
                    native_id=native_id,
                    title=title_txt,
                    year=year,
                    url=href,
                    extra={"raw_citation": raw_txt},
                )
            )
        return parsed_list

    ref_nodes = soup.select(
        "div[id*='nxgp-kcms-data-ref-references'] ul.ebBd > li, "
        "#refpart li, .refer-list li, div[id*='reference'] ul li, .ebBd ul.ebUl li"
    )
    cited_nodes = soup.select(
        "#quoted-citations ul.ebBd > li, "
        "div[id*='nxgp-kcms-data-ref-citations'] ul.ebBd > li, "
        "#citedpart li, .cited-list li, div[id*='cited'] ul li"
    )

    return _parse_li_list(ref_nodes), _parse_li_list(cited_nodes)


class CNKIProvider(BaseProvider):
    """中国知网（CNKI）校园门户自适应数据源插件。"""

    provider_id = "cnki"
    display_name = "中国知网 (CNKI)"
    requires_browser_auth = True

    async def check_auth(self) -> AuthStatus:
        """检查当前知网门户连接与机构权限状态。"""
        return await get_provider_auth_status(profile_name=self.profile_name, provider=self.provider_id)

    def _build_direct_detail_url(self, native_id: str, active_origin: str) -> str:
        """当缓存中无现成 URL 且当前处于非 WebVPN 直连/CARSI 域名时，按 dbname:filename 构造直达详情链接。"""
        if ":" in native_id:
            dbname, filename = native_id.split(":", 1)
        else:
            dbname, filename = "CJFD", native_id
        dbcode = dbname[:4] if len(dbname) >= 4 else "CJFD"
        qs = urlencode({"dbcode": dbcode, "dbname": dbname, "filename": filename})
        if active_origin and "cnki.net" in active_origin.lower():
            return f"https://kns.cnki.net/kcms/detail/detail.aspx?{qs}"
        return ""

    async def _acquire_working_page(self, context: BrowserContext) -> tuple[Page, str]:
        """获取或通过独立认证底座 `CampusAuthBroker` 自动 JIT 单点登录解锁知网工作标签页。"""
        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        broker = CampusAuthBroker(profile_name=self.profile_name)
        passport = broker.load_state()

        existing_page, inst = await sniff_provider_tab(context, provider=self.provider_id)
        # 若已有带机构登录态（或 WebVPN）的知网标签页，直接复用！
        if existing_page is not None and (inst or (saved_bm and saved_bm.access_mode == "webvpn")):
            await assert_page_clear_of_gates(existing_page)
            bm = build_bookmark_from_page(
                existing_page.url,
                inst or (saved_bm.institution_name if saved_bm else ""),
                provider="cnki",
            )
            state.bookmarks[self.provider_id] = bm
            save_profile_session(state)
            return existing_page, bm.entry_url

        # 核心解耦联动：若用户已通过 `campus-auth login` 登录过本校门户，
        # 但尚未打开知网，此处自动调用独立认证底座按需完成知网 CARSI 单点登录！
        if passport.university and passport.university.idp_entity_id:
            try:
                unlocked_page = await broker.ensure_resource_unlocked(context, "cnki")
                await assert_page_clear_of_gates(unlocked_page)
                _, inst = await sniff_provider_tab(context, provider=self.provider_id)
                bm = build_bookmark_from_page(
                    unlocked_page.url,
                    inst or passport.university.name_zh,
                    provider="cnki",
                )
                state.bookmarks[self.provider_id] = bm
                save_profile_session(state)
                return unlocked_page, bm.entry_url
            except CampusAuthError as err:
                raise map_campus_auth_error(err) from err

        if existing_page is not None:
            await assert_page_clear_of_gates(existing_page)
            bm = build_bookmark_from_page(existing_page.url, inst, provider="cnki")
            state.bookmarks[self.provider_id] = bm
            save_profile_session(state)
            return existing_page, bm.entry_url

        default_entry = saved_bm.entry_url if saved_bm and saved_bm.entry_url else PROVIDER_PORTAL_SPECS["cnki"]["direct_url"]
        page = await context.new_page()
        await page.goto(default_entry, wait_until="domcontentloaded", timeout=30000)
        await assert_page_clear_of_gates(page)
        _, inst = await sniff_provider_tab(context, provider=self.provider_id)
        bm = build_bookmark_from_page(page.url, inst or (saved_bm.institution_name if saved_bm else ""), provider="cnki")
        state.bookmarks[self.provider_id] = bm
        save_profile_session(state)
        return page, bm.entry_url

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """在已认证的知网浏览器上下文中执行文献检索、条件筛选与元数据缓存。"""
        await self.rate_limiter.wait_before_request(self.provider_id)

        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        start_url = saved_bm.entry_url if saved_bm and saved_bm.entry_url else PROVIDER_PORTAL_SPECS["cnki"]["direct_url"]

        async with connect_profile_browser(
            profile_name=self.profile_name,
            auto_launch=True,
            start_url=start_url,
        ) as (_, context, _):
            page, entry_url = await self._acquire_working_page(context)

            # 若当前停留在单篇详情页或阅读页，跳回同源检索入口页
            if "/kcms" in page.url.lower() or "kxreader" in page.url.lower():
                await page.goto(entry_url, wait_until="domcontentloaded", timeout=25000)
                await assert_page_clear_of_gates(page)

            # 定位知网检索输入框（兼容 2026 新版首页 textarea#txt_SearchText 与 KNS8S 结果页 #txt_search）
            search_input_sel = "textarea#txt_SearchText, #txt_search, textarea.search-input, input.search-input, #txt_1_value1"
            try:
                await page.wait_for_selector(search_input_sel, state="visible", timeout=15000)
            except Exception as exc:
                await assert_page_clear_of_gates(page)
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    "未能在当前页面定位到知网检索输入框，可能当前门户停留在非检索导航页。",
                    action_hint="请在已打开的浏览器窗口点进知网检索首页，然后再重新执行命令。",
                    details={"current_url": page.url},
                ) from exc

            # 构建检索词
            effective_query = query.query.strip()
            input_loc = page.locator(search_input_sel).first
            await input_loc.click()
            await input_loc.fill(effective_query)

            # 点击检索按钮（兼容 2026 新版首页 div.search-btn，避开 a.ai-btn 问AI按钮）
            btn_loc = page.locator("div.search-btn, input.search-btn, button.search-btn, #btnSearch").first
            if await btn_loc.count() > 0 and await btn_loc.is_visible():
                await btn_loc.click()
            else:
                await input_loc.press("Enter")

            # 等待检索结果列表或无结果提示渲染完成
            await page.wait_for_load_state("domcontentloaded", timeout=20000)
            try:
                await page.wait_for_selector(
                    "table.result-table-list tbody tr, .no-content, .empty-tip",
                    timeout=18000,
                )
            except Exception:
                await assert_page_clear_of_gates(page)

            await assert_page_clear_of_gates(page)

            # 按需切换文献类型 Tab（学术期刊 / 学位论文 / 会议 / 报纸）
            if len(query.doc_types) == 1:
                tab_text_map = {
                    DocType.JOURNAL: "学术期刊",
                    DocType.THESIS: "学位论文",
                    DocType.THESIS_MASTER: "学位论文",
                    DocType.THESIS_PHD: "学位论文",
                    DocType.CONFERENCE: "会议",
                    DocType.NEWSPAPER: "报纸",
                    DocType.STANDARD: "标准",
                }
                target_tab = tab_text_map.get(query.doc_types[0])
                if target_tab:
                    tab_loc = page.locator(f"ul.doctype-menus li:has-text('{target_tab}'), .classify-nav a:has-text('{target_tab}')").first
                    if await tab_loc.count() > 0 and await tab_loc.is_visible():
                        await tab_loc.click()
                        await asyncio.sleep(1.5)

            # 2026 新版知网支持在左侧 #divGroup “来源类别”勾选核心期刊原生分面过滤
            if query.core_only:
                for core_title in ("北大核心", "CSCD", "CSSCI", "EI"):
                    cb_loc = page.locator(
                        f"#divGroup input[type='checkbox'][title='{core_title}'], #divGroup a[title='{core_title}']"
                    ).first
                    if await cb_loc.count() > 0 and await cb_loc.is_visible():
                        try:
                            await cb_loc.click()
                            await asyncio.sleep(1.2)
                            break  # 勾选首个高权重核心分面即可大幅提纯，若需多选避免部分版本单选互斥刷新
                        except Exception:
                            pass

            # 按需切换排序（2026 新版知网默认按发表时间 li#PT 排序，故相关度也需显式支持点击 li#FFD）
            sort_sel_map = {
                SortOrder.RELEVANCE: "li#FFD, #orderList li[data-sort='FFD']",
                SortOrder.CITED: "li#CF, #CF, #orderList li:has-text('被引')",
                SortOrder.DATE: "li#PT, #PT, #orderList li:has-text('发表时间')",
                SortOrder.DOWNLOADS: "li#DFR, #DFR, #orderList li:has-text('下载')",
            }
            sort_sel = sort_sel_map.get(query.sort)
            if sort_sel:
                s_loc = page.locator(sort_sel).first
                if await s_loc.count() > 0 and await s_loc.is_visible():
                    cls_attr = (await s_loc.get_attribute("class")) or ""
                    if "cur" not in cls_attr.split():
                        await s_loc.click()
                        await asyncio.sleep(1.5)

            # 按需翻页（page > 1）
            if query.page > 1:
                for _ in range(1, query.page):
                    next_loc = page.locator("#PageNext, a.pagesnums:has-text('下一页')").first
                    if await next_loc.count() > 0 and await next_loc.is_visible():
                        await next_loc.click()
                        await asyncio.sleep(1.6)
                    else:
                        break

            html = await page.content()
            papers, total_found = parse_cnki_search_results_html(html, base_page_url=page.url)

        # 本地二次精准过滤（年份区间、作者、期刊、硕博细分、核心期刊保底过滤）
        filtered: list[UnifiedPaper] = []
        for p in papers:
            if query.year_start and p.year and p.year < query.year_start:
                continue
            if query.year_end and p.year and p.year > query.year_end:
                continue
            if query.author and not any(query.author.lower() in a.lower() for a in p.authors):
                continue
            if query.venue and query.venue.lower() not in p.venue.lower():
                continue
            if DocType.THESIS_PHD in query.doc_types and len(query.doc_types) == 1 and p.doc_type != DocType.THESIS_PHD:
                continue
            if DocType.THESIS_MASTER in query.doc_types and len(query.doc_types) == 1 and p.doc_type != DocType.THESIS_MASTER:
                continue
            if query.core_only:
                core_markers = {"北大核心", "CSSCI", "CSCD", "EI", "SCI", "SSCI", "CCF-T1中文", "CCF-T2中文", "AMI核心"}
                # 若列表页未直接露出期刊等级角标，保留由用户在 detail 阶段核验或命中内置权威期刊库的条目
                if p.quality_tags and not (set(p.quality_tags) & core_markers):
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

    async def _open_detail_page(self, context: BrowserContext, native_id: str) -> tuple[Page, UnifiedPaper | None]:
        """在浏览器上下文中定位并打开目标文献的 KCMS2 详情页。"""
        uri = f"cnki:{native_id}"
        cached = self.cache_db.get_paper(uri)
        state = load_profile_session(self.profile_name)
        saved_bm = state.bookmarks.get(self.provider_id)
        active_origin = saved_bm.active_origin if saved_bm else ""

        target_url = cached.url if cached and cached.url else self._build_direct_detail_url(native_id, active_origin)
        if not target_url:
            raise ScholarBridgeError(
                ErrorCode.NOT_FOUND,
                f"本地缓存中未找到文献 `cnki:{native_id}` 的门户详情链接，且当前门户处于 WebVPN 动态重写模式无法盲拼 URL。",
                action_hint="请先运行 `acad search` 检索该文献以自动缓存当前校园门户会话下的有效详情链接。",
            )

        page = await context.new_page()
        await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        await assert_page_clear_of_gates(page)
        try:
            await page.wait_for_selector(".wx-tit h1, #ChDivSummary, #DownLoadParts", timeout=12000)
        except Exception:
            await assert_page_clear_of_gates(page)
        return page, cached

    async def get_detail(self, native_id: str, refresh: bool = False) -> UnifiedPaper:
        """获取知网单篇文献完整元数据详情（已完整缓存摘要时可直接命中本地缓存）。"""
        uri = f"cnki:{native_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        await self.rate_limiter.wait_before_request(self.provider_id)
        async with connect_profile_browser(profile_name=self.profile_name, auto_launch=True) as (_, context, _):
            page, fallback = await self._open_detail_page(context, native_id)
            try:
                html = await page.content()
                paper = parse_cnki_detail_html(html, page_url=page.url, fallback_paper=fallback)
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
        """提取知网文献详情页底部的参考文献与引证文献列表。"""
        await self.rate_limiter.wait_before_request(self.provider_id)
        async with connect_profile_browser(profile_name=self.profile_name, auto_launch=True) as (_, context, _):
            page, fallback = await self._open_detail_page(context, native_id)
            try:
                # 滚动至页面底部以触发知网引文模块的异步懒加载
                await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(1.8)
                # 若需要引证文献，点击 2026 新版引证文献 Tab 触发 #quoted-citations 渲染
                if direction in ("both", "cited-by"):
                    cit_tab = page.locator("ul.module-tab li.citations, #refpartdiv li.citations").first
                    if await cit_tab.count() > 0 and await cit_tab.is_visible():
                        try:
                            await cit_tab.click()
                            await asyncio.sleep(1.2)
                        except Exception:
                            pass
                html = await page.content()
                paper = parse_cnki_detail_html(html, page_url=page.url, fallback_paper=fallback)
                self.cache_db.upsert_paper(paper)
                refs, cited_by = parse_cnki_citation_items_html(html, base_page_url=page.url, limit=limit)
            finally:
                await page.close()

        if direction == "refs":
            cited_by = []
        elif direction == "cited-by":
            refs = []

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
        """按需获取知网文献全文：HTML 在线阅读页直提 Markdown（首选） -> PDF 转 Markdown（次选） -> CAJ 原文件兜底。"""
        uri = f"cnki:{native_id}"
        output_dir = output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        # 1. 优先检查本地全文归档缓存（命中缓存不消耗任何网络请求与图书馆下载配额！）
        if not force_refresh:
            cached_record = self.cache_db.get_cached_fulltext_paths(uri)
            cached_paper = self.cache_db.get_paper(uri)
            if cached_record is not None:
                orig_mode, cached_md, cached_raw = cached_record
                if prefer_format == "md" and cached_md:
                    src_md = Path(cached_md)
                    dst_md = output_dir / src_md.name
                    if src_md.resolve() != dst_md.resolve():
                        shutil.copy2(src_md, dst_md)
                    md_text = dst_md.read_text(encoding="utf-8")
                    outline = extract_markdown_outline(md_text)
                    return FulltextResult(
                        uri=uri,
                        title=cached_paper.title if cached_paper else dst_md.stem,
                        extraction_mode="cached",
                        markdown_path=str(dst_md),
                        raw_file_path=cached_raw,
                        char_count=len(md_text),
                        line_count=len(md_text.splitlines()),
                        outline=outline,
                        preview=md_text[:600],
                        notice=f"已直接复用本地缓存全文（原始提取通道：{orig_mode}），未扣减下载配额。",
                    )

        # 2. 校验全文下载礼貌配额熔断保护
        self.rate_limiter.check_download_quota(self.provider_id)
        await self.rate_limiter.wait_before_request(self.provider_id)

        cache_archive_dir = get_default_papers_cache_dir()

        async with connect_profile_browser(profile_name=self.profile_name, auto_launch=True) as (_, context, _):
            detail_page, fallback = await self._open_detail_page(context, native_id)
            try:
                detail_html = await detail_page.content()
                paper = parse_cnki_detail_html(detail_html, page_url=detail_page.url, fallback_paper=fallback)
                self.cache_db.upsert_paper(paper)
                safe_stem = f"{sanitize_filename(paper.title)}_{re.sub(r'[^a-zA-Z0-9]', '_', native_id)[-12:]}"

                # === 通道 A：优先走知网 HTML 在线阅读页（KXReader）直提原生结构化 Markdown ===
                if prefer_format == "md" and paper.has_html_fulltext:
                    reader_page: Page | None = None
                    try:
                        if paper.html_reader_url:
                            reader_page = await context.new_page()
                            await reader_page.goto(paper.html_reader_url, wait_until="domcontentloaded", timeout=30000)
                        else:
                            html_btn = detail_page.locator(
                                "li.btn-html > a, #onlineRead, a.btn-html, a:has-text('HTML阅读')"
                            ).first
                            if await html_btn.count() > 0:
                                async with context.expect_page(timeout=20000) as new_page_info:
                                    await html_btn.click()
                                reader_page = await new_page_info.value
                                await reader_page.wait_for_load_state("domcontentloaded", timeout=25000)

                        if reader_page is not None:
                            await assert_page_clear_of_gates(reader_page)
                            await asyncio.sleep(2.0)
                            # 分步滚动触发 KXReader 章节与公式完整渲染
                            await reader_page.evaluate(
                                """async () => {
                                    const step = Math.max(600, window.innerHeight);
                                    for (let y = 0; y < document.body.scrollHeight; y += step) {
                                        window.scrollTo(0, y);
                                        await new Promise(r => setTimeout(r, 180));
                                    }
                                    window.scrollTo(0, 0);
                                }"""
                            )
                            reader_html = await reader_page.content()
                            md_text = convert_academic_html_to_markdown(reader_html, paper=paper)
                            if len(md_text.strip()) > len(paper.abstract) + 300:
                                cache_md_path = cache_archive_dir / f"{safe_stem}.md"
                                out_md_path = output_dir / f"{safe_stem}.md"
                                cache_md_path.write_text(md_text, encoding="utf-8")
                                if cache_md_path.resolve() != out_md_path.resolve():
                                    shutil.copy2(cache_md_path, out_md_path)
                                self.rate_limiter.record_download(self.provider_id)
                                self.cache_db.save_fulltext_record(uri, "html_reader", str(cache_md_path), None)
                                outline = extract_markdown_outline(md_text)
                                return FulltextResult(
                                    uri=uri,
                                    title=paper.title,
                                    extraction_mode="html_reader",
                                    markdown_path=str(out_md_path),
                                    char_count=len(md_text),
                                    line_count=len(md_text.splitlines()),
                                    outline=outline,
                                    preview=md_text[:600],
                                    notice="已通过知网 HTML 在线阅读页直提原生结构化 Markdown。",
                                )
                    finally:
                        if reader_page is not None:
                            await reader_page.close()

                # === 通道 B：下载 PDF 并使用 PyMuPDF4LLM 转换为 Markdown ===
                pdf_loc = detail_page.locator("#pdfDown, a.btn-dlpdf, a[name='pdfDown'], a:has-text('PDF下载')").first
                if await pdf_loc.count() > 0:
                    downloaded_pdf = await download_file_via_action(
                        context=context,
                        page=detail_page,
                        trigger_coro=lambda: pdf_loc.click(),
                        dest_dir=cache_archive_dir,
                        filename_stem=safe_stem,
                    )
                    self.rate_limiter.record_download(self.provider_id)
                    out_pdf_path = output_dir / downloaded_pdf.name
                    if downloaded_pdf.resolve() != out_pdf_path.resolve():
                        shutil.copy2(downloaded_pdf, out_pdf_path)

                    if prefer_format == "pdf":
                        self.cache_db.save_fulltext_record(uri, "pdf_converted", None, str(downloaded_pdf))
                        return FulltextResult(
                            uri=uri,
                            title=paper.title,
                            extraction_mode="pdf_converted",
                            raw_file_path=str(out_pdf_path),
                            notice="已成功下载原始 PDF 文件。",
                        )

                    md_text = convert_pdf_to_markdown(downloaded_pdf, paper=paper)
                    cache_md_path = cache_archive_dir / f"{safe_stem}.md"
                    out_md_path = output_dir / f"{safe_stem}.md"
                    cache_md_path.write_text(md_text, encoding="utf-8")
                    if cache_md_path.resolve() != out_md_path.resolve():
                        shutil.copy2(cache_md_path, out_md_path)

                    self.cache_db.save_fulltext_record(uri, "pdf_converted", str(cache_md_path), str(downloaded_pdf))
                    outline = extract_markdown_outline(md_text)
                    return FulltextResult(
                        uri=uri,
                        title=paper.title,
                        extraction_mode="pdf_converted",
                        markdown_path=str(out_md_path),
                        raw_file_path=str(out_pdf_path),
                        char_count=len(md_text),
                        line_count=len(md_text.splitlines()),
                        outline=outline,
                        preview=md_text[:600],
                        notice="已下载官方 PDF 并自动转换为结构化 Markdown。",
                    )

                # === 通道 C：早年纯 CAJ 独家文献原文件下载兜底 ===
                caj_loc = detail_page.locator("#cajDown, a.btn-dlcaj, a[name='cajDown'], a:has-text('CAJ下载')").first
                if await caj_loc.count() > 0:
                    downloaded_caj = await download_file_via_action(
                        context=context,
                        page=detail_page,
                        trigger_coro=lambda: caj_loc.click(),
                        dest_dir=cache_archive_dir,
                        filename_stem=safe_stem,
                    )
                    self.rate_limiter.record_download(self.provider_id)
                    out_caj_path = output_dir / downloaded_caj.name
                    if downloaded_caj.resolve() != out_caj_path.resolve():
                        shutil.copy2(downloaded_caj, out_caj_path)
                    self.cache_db.save_fulltext_record(uri, "caj_raw", None, str(downloaded_caj))
                    return FulltextResult(
                        uri=uri,
                        title=paper.title,
                        extraction_mode="caj_raw",
                        raw_file_path=str(out_caj_path),
                        preview=paper.abstract,
                        notice="该文献仅提供知网专有 CAJ 格式（无 HTML 阅读及 PDF 版），已为您下载原始 .caj 文件。",
                    )

                raise ScholarBridgeError(
                    ErrorCode.FULLTEXT_UNAVAILABLE,
                    f"未能找到文献《{paper.title}》的可用全文下载或在线阅读按钮。",
                    action_hint="请检查当前校园图书馆账号是否订购了该子库（如博硕士论文库或特定期刊专辑）。",
                )
            finally:
                await detail_page.close()
