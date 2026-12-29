"""全球 DOI 元数据解析与高校图书馆外文订阅付费墙全文下载器（`doi:10.xxxx/...`）。

核心混合架构（Hybrid Foreign Resolver）：
1. 元数据与合法免费 OA 探测层（API-First）：
   - 优先查询 OpenAlex `/works/https://doi.org/{doi}` 与 Crossref `/works/{doi}`；
   - 若发现合法免费 Open Access PDF（作者自存档 arXiv / PMC / 金色 OA），直接通过 HTTP 秒下并转 Markdown，
     不消耗校园网浏览器资源。
2. 高校图书馆订阅付费墙解析层（Institutional Browser-Bridge）：
   - 当论文位于 **IEEE Xplore、Elsevier ScienceDirect、SpringerLink、Nature、Wiley/AGU、ACM、Taylor & Francis**
     等商业出版商付费墙内时，自动连接已认证的校园持久化浏览器会话打开 `https://doi.org/{doi}`；
   - 自动识别主流国际出版商官方 PDF 下载按钮并触发下载，随后通过 `core.converter` 转为带行号大纲的 Markdown！
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shutil
from typing import Any
from urllib.parse import quote, urlparse

from playwright.async_api import Page

from scholar_bridge.core.browser import (
    assert_page_clear_of_gates,
    connect_profile_browser,
    download_file_via_action,
    is_cdp_alive,
)
from scholar_bridge.core.config import get_default_papers_cache_dir, load_global_config, load_profile_session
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
    UnifiedPaper,
)
from scholar_bridge.core.ranking import enrich_quality_tags
from scholar_bridge.providers.base import BaseProvider
from scholar_bridge.providers.openalex import OPENALEX_API_BASE, POLITE_MAILTO, parse_openalex_work

CROSSREF_API_BASE = "https://api.crossref.org/works"

# 国际主流学术出版商详情页的官方 PDF 下载按钮选择器矩阵
PUBLISHER_PDF_BUTTON_SELECTORS: tuple[str, ...] = (
    # Elsevier / ScienceDirect
    "a.ViewPDF",
    "a.pdf-download",
    "li.ViewPDF a",
    "a[href*='pdfft'][href*='isDTMRedir']",
    # IEEE Xplore
    "a.stats-document-lh-action-downloadPdf_2",
    "a[href*='/stamp/stamp.jsp']",
    "xpl-document-header a:has-text('PDF')",
    # SpringerLink / Nature
    "a[data-track-action='download pdf']",
    "a.c-pdf-download__link",
    # Wiley / AGU (Water Resources Research, JGR 等)
    "a.pdf-download[href*='/pdfdirect/']",
    "a[href*='/doi/pdfdirect/']",
    "a[href*='/doi/epdf/']",
    # ACM Digital Library / Taylor & Francis / SAGE / MDPI
    "a.btn--red[href*='/doi/pdf/']",
    "a.show-pdf",
    "a[title*='Download PDF']",
    "a.UD_ArticlePDF",
    # 通用学术出版商兜底选择器
    "a[href$='.pdf']:has-text('PDF')",
    "a:has-text('Download PDF')",
)


def build_direct_saml_sso_url(landing_url: str, idp_entity_id: str) -> str | None:
    """当已知高校 CARSI / Shibboleth IdP EntityID（如 https://idp.<school>.edu.cn/idp/shibboleth）时，
    直接构造主流国际出版商的 0 秒一步直达 SAML 机构认证 URL！
    """
    idp = idp_entity_id.strip()
    if not idp:
        return None
    host = (urlparse(landing_url).hostname or "").lower()
    enc_target = quote(landing_url, safe="")
    enc_idp = quote(idp, safe="")

    if "nature.com" in host:
        return f"https://sp.nature.com/saml/login?idp={enc_idp}&targetUrl={enc_target}"
    if "springer.com" in host or "biomedcentral.com" in host:
        return f"https://sp.springer.com/saml/login?idp={enc_idp}&targetUrl={enc_target}"
    if "ieeexplore.ieee.org" in host:
        return f"https://ieeexplore.ieee.org/servlet/wayf.jsp?entityId={enc_idp}&url={enc_target}"
    if "sciencedirect.com" in host:
        return f"https://auth.elsevier.com/ShibAuth/institutionLogin?entityID={enc_idp}&appReturnURL={enc_target}"
    if "onlinelibrary.wiley.com" in host:
        return f"https://onlinelibrary.wiley.com/action/ssostart?idp={enc_idp}&redirectUri={enc_target}"
    return None


def build_institutional_wayf_url(landing_url: str, inst_en: str = "") -> str | None:
    """针对主流国际出版商构造通用官方 Wayfinder 高校机构搜索入口 URL（支持任意高校按英文名一键检索）。"""
    host = (urlparse(landing_url).hostname or "").lower()
    if any(d in host for d in ("nature.com", "springer.com", "biomedcentral.com")):
        base = f"https://wayf.springernature.com/?redirect_uri={quote(landing_url, safe='')}"
        if inst_en.strip():
            base += f"&search={quote(inst_en.strip())}"
        return base
    if "sciencedirect.com" in host:
        return f"https://www.sciencedirect.com/science/activate/shibboleth?targetURL={quote(landing_url, safe='')}"
    return None


async def try_activate_institutional_access(
    page: Page,
    inst_en: str = "",
    inst_zh: str = "",
    idp_entity_id: str = "",
) -> bool:
    """在国际出版商（Nature / Springer / Elsevier / IEEE / Wiley）付费墙页面自动唤起高校机构权限。

    双引擎机制：
    1. 极速 SAML 直达通道：若配置了学校的 CARSI IdP EntityID，
       一步直跳出版商 SAML 端点唤醒学校统一身份认证（若浏览器已有门户 SSO 会话则自动免密回跳解锁 PDF！）；
    2. 通用 Wayfinder 搜索通道：适用于任意未配置 IdP EntityID 的高校，自动通过 `wayf.springernature.com/?search=...`
       或页面 `Access through your institution` 搜索并点击学校名称完成跳转。
    """
    current_url = page.url

    # 优先走 SAML IdP 0 秒一步直连（支持 Nature / Springer / IEEE / Elsevier / Wiley）
    direct_saml = build_direct_saml_sso_url(current_url, idp_entity_id)
    if direct_saml:
        await page.goto(direct_saml, wait_until="domcontentloaded", timeout=35000)
        await asyncio.sleep(3.0)
        # 若跳到了学校统一身份认证登录框且会话未登录，此处立即安全挂起并提示用户在浏览器窗口登录
        await assert_page_clear_of_gates(page)
        return True

    wayf_url = build_institutional_wayf_url(current_url, inst_en=inst_en)

    if wayf_url:
        await page.goto(wayf_url, wait_until="domcontentloaded", timeout=30000)
        await assert_page_clear_of_gates(page)
        # 在 wayf.springernature.com/?search=... 结果页可直接命中 a[href*='saml/login']
        direct_hit = page.locator(f"a[href*='saml/login']:has-text('{inst_en}')").first
        if await direct_hit.count() > 0 and await direct_hit.is_visible():
            await direct_hit.click()
            await page.wait_for_load_state("domcontentloaded", timeout=30000)
            await asyncio.sleep(3.0)
            await assert_page_clear_of_gates(page)
            return True
    else:
        # 通用出版商（IEEE / Wiley / ACM / T&F）点击页面上的机构登录入口
        inst_triggers = (
            "a:has-text('Access through your institution')",
            "button:has-text('Access through your institution')",
            "a:has-text('Institutional Sign In')",
            "a:has-text('Institutional Login')",
            "a[data-test='access-through-your-institution-link']",
            "a.inst-sign-in",
        )
        clicked = False
        for sel in inst_triggers:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible():
                await loc.click()
                clicked = True
                break
        if not clicked:
            return False
        await asyncio.sleep(2.0)

    await assert_page_clear_of_gates(page)

    # 在 Wayfinder / SeamlessAccess 机构搜索框中输入学校英文名（失败回退中文名）
    search_selectors = (
        "input#searchFormTextInput",
        "input[name='search']",
        "input[type='search']",
        "input[placeholder*='institution' i]",
        "input[placeholder*='university' i]",
        "input[aria-label*='institution' i]",
    )
    input_box = None
    for sel in search_selectors:
        loc = page.locator(sel).first
        if await loc.count() > 0 and await loc.is_visible():
            input_box = loc
            break

    if input_box is None:
        return False

    for query_name in (inst_en, inst_zh):
        if not query_name:
            continue
        await input_box.click()
        await input_box.fill(query_name)
        await asyncio.sleep(1.5)

        # 查找下拉候选列表中包含学校名称的可点击项
        option_selectors = (
            f"a:has-text('{query_name}')",
            f"li:has-text('{query_name}') a",
            f"button:has-text('{query_name}')",
            f"[role='option']:has-text('{query_name}')",
            f"div.search-result:has-text('{query_name}')",
        )
        for opt_sel in option_selectors:
            opt = page.locator(opt_sel).first
            if await opt.count() > 0 and await opt.is_visible():
                await opt.click()
                await page.wait_for_load_state("domcontentloaded", timeout=30000)
                await asyncio.sleep(3.0)
                # 若跳转到了学校统一身份认证登录框且未登录，此处会立即安全抛出 AUTH_REQUIRED 提醒用户登录
                await assert_page_clear_of_gates(page)
                return True

    return False


def normalize_doi(raw: str) -> str:
    """清理并校验 DOI 字符串（例如 'https://doi.org/10.1016/xxx' -> '10.1016/xxx'）。"""
    cleaned = raw.strip()
    cleaned = re.sub(r"^doi:", "", cleaned, flags=re.I).strip()
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", cleaned, flags=re.I).strip()
    if not cleaned.startswith("10.") or "/" not in cleaned:
        raise ScholarBridgeError(
            ErrorCode.INVALID_URI,
            f"无效的 DOI 格式：'{raw}'（标准 DOI 以 '10.' 开头，如 `doi:10.1029/2023WR035123`）。",
        )
    return cleaned


def parse_crossref_message(msg: dict[str, Any], doi: str) -> UnifiedPaper:
    """纯函数：将 Crossref `/works/{doi}` 返回的元数据转换为 UnifiedPaper。"""
    titles = msg.get("title") or []
    title = re.sub(r"\s+", " ", str(titles[0] if titles else doi)).strip()

    authors: list[str] = []
    for a in msg.get("author") or []:
        given = str(a.get("given") or "").strip()
        family = str(a.get("family") or "").strip()
        full = f"{given} {family}".strip() if given and family else (family or given)
        if full:
            authors.append(full)

    containers = msg.get("container-title") or []
    venue = str(containers[0] if containers else "").strip()

    issued = ((msg.get("issued") or {}).get("date-parts") or [[]])[0]
    year = int(issued[0]) if issued and isinstance(issued[0], int) else None

    volume = str(msg.get("volume") or "").strip()
    issue = str(msg.get("issue") or "").strip()
    pages = str(msg.get("page") or "").strip()

    raw_abs = str(msg.get("abstract") or "")
    abstract = re.sub(r"<[^>]+>", " ", raw_abs)
    abstract = re.sub(r"\s+", " ", abstract).strip()

    cited_count = int(msg.get("is-referenced-by-count") or 0)
    issns = msg.get("ISSN") or []
    issn = str(issns[0]) if issns else ""

    pdf_url = ""
    for link in msg.get("link") or []:
        if "pdf" in str(link.get("content-type") or "").lower():
            candidate = str(link.get("URL") or "").strip()
            if candidate:
                pdf_url = candidate
                break

    quality_tags = enrich_quality_tags(venue, [])

    return UnifiedPaper(
        uri=f"doi:{doi}",
        provider="doi",
        native_id=doi,
        title=title,
        authors=authors,
        venue=venue,
        year=year,
        doc_type=DocType.JOURNAL,
        volume=volume,
        issue=issue,
        pages=pages,
        doi=doi,
        issn_or_cn=issn,
        abstract=abstract,
        cited_count=cited_count,
        quality_tags=quality_tags,
        url=f"https://doi.org/{doi}",
        pdf_download_url=pdf_url,
        has_pdf_fulltext=bool(pdf_url),
    )


class InstitutionalDOIProvider(BaseProvider):
    """全球 DOI 精确解析与校园图书馆外文订阅全文下载插件。"""

    provider_id = "doi"
    display_name = "全球 DOI 解析 & 校园图书馆外文订阅全文下载器 (IEEE/Elsevier/Springer/Wiley)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        state = load_profile_session(self.profile_name)
        alive = await is_cdp_alive(state.cdp_port)
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="hybrid_oa_plus_campus_browser" if alive else "open_oa_api_only",
            active_origin="https://doi.org",
            entry_url=CROSSREF_API_BASE,
            browser_running=bool(alive),
            cdp_endpoint=f"http://127.0.0.1:{state.cdp_port}" if alive and state.cdp_port else "",
            message=(
                "元数据与 OA 免费通道已就绪；校园持久化浏览器在线，支持直接解析学校已订购的 IEEE/Elsevier/Springer 外文全文。"
                if alive
                else "元数据与 OA 免费 PDF 通道就绪；若遇外文付费墙论文，运行 `acad auth login` 连接校园网后即可自动下载机构订阅 PDF。"
            ),
        )

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """若传入的是 DOI 则直接精确解析；若为关键词则自动委托 OpenAlex 检索带 DOI 的国际文献。"""
        q = query.query.strip()
        if q.lower().startswith("10.") or "doi.org/10." in q.lower():
            paper = await self.get_detail(q)
            return SearchResultPage(
                provider=self.provider_id,
                query=q,
                page=1,
                total_found=1,
                returned_count=1,
                items=[paper],
            )
        from scholar_bridge.providers.openalex import OpenAlexProvider

        oa_prov = OpenAlexProvider(
            profile_name=self.profile_name,
            cache_db=self.cache_db,
            rate_limiter=self.rate_limiter,
        )
        return await oa_prov.search(query)

    async def get_detail(self, native_id: str, refresh: bool = False) -> UnifiedPaper:
        """联合 OpenAlex（含全球 OA PDF 定位）与 Crossref 获取最完整的 DOI 元数据。"""
        doi = normalize_doi(native_id)
        uri = f"doi:{doi}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        paper: UnifiedPaper | None = None
        async with create_async_http_client(timeout_sec=20.0) as client:
            # 1. 优先查 OpenAlex，因为其自带与 Unpaywall 同源的全球合法 OA PDF 直链与还原摘要
            oa_resp = await client.get(
                f"{OPENALEX_API_BASE}/works/https://doi.org/{doi}",
                params={"mailto": POLITE_MAILTO},
            )
            if oa_resp.status_code == 200:
                oa_paper = parse_openalex_work(oa_resp.json())
                paper = oa_paper.model_copy(
                    update={"uri": uri, "provider": "doi", "native_id": doi}
                )

            # 2. 若 OpenAlex 未收录或缺失摘要，补充查询 Crossref 官方注册库
            if paper is None or not paper.abstract:
                cr_resp = await client.get(f"{CROSSREF_API_BASE}/{doi}")
                if cr_resp.status_code == 200:
                    msg = (cr_resp.json() or {}).get("message") or {}
                    cr_paper = parse_crossref_message(msg, doi=doi)
                    if paper is None:
                        paper = cr_paper
                    elif cr_paper.abstract and not paper.abstract:
                        paper.abstract = cr_paper.abstract

        if paper is None:
            raise ScholarBridgeError(
                ErrorCode.NOT_FOUND,
                f"未能在 OpenAlex 或 Crossref 注册库中找到 DOI `{doi}`。",
            )

        self.cache_db.upsert_paper(paper)
        return paper

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """通过 DOI 关联的 OpenAlex 图谱获取双向引文网络。"""
        doi = normalize_doi(native_id)
        from scholar_bridge.providers.openalex import OpenAlexProvider

        oa_prov = OpenAlexProvider(
            profile_name=self.profile_name,
            cache_db=self.cache_db,
            rate_limiter=self.rate_limiter,
        )
        return await oa_prov.get_citations(doi, direction=direction, limit=limit)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """先尝试合法免费 OA 直链秒下；若为商业付费墙论文，则通过校园持久化浏览器自动下载机构订阅 PDF。"""
        doi = normalize_doi(native_id)
        uri = f"doi:{doi}"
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
                    notice="已直接复用本地缓存的 DOI 外文全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        paper = await self.get_detail(doi, refresh=False)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_doi_slug = re.sub(r"[^a-zA-Z0-9]", "_", doi)[-20:]
        safe_stem = f"{sanitize_filename(paper.title)}_{safe_doi_slug}"
        cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"

        # === 第一级：免费合法 Open Access PDF 高速直下 ===
        if paper.pdf_download_url:
            try:
                async with create_async_http_client(timeout_sec=45.0) as client:
                    resp = await client.get(paper.pdf_download_url)
                    if resp.status_code == 200 and resp.content[:5].startswith(b"%PDF"):
                        cached_pdf.write_bytes(resp.content)
                        return self._finalize_pdf_result(
                            uri=uri,
                            paper=paper,
                            cached_pdf=cached_pdf,
                            output_dir=output_dir,
                            safe_stem=safe_stem,
                            prefer_format=prefer_format,
                            notice="已通过全球免费 OA 直链下载官方 PDF 并转为结构化 Markdown（零校园网消耗）。",
                        )
            except Exception:
                pass

        # === 第二级：校园图书馆门户浏览器桥接下载商业付费墙订阅全文（IEEE / Elsevier / Springer / Wiley） ===
        await self.rate_limiter.wait_before_request(self.provider_id)
        async with connect_profile_browser(
            profile_name=self.profile_name,
            auto_launch=True,
            start_url=f"https://doi.org/{doi}",
        ) as (_, context, _):
            page = await context.new_page()
            try:
                await page.goto(f"https://doi.org/{doi}", wait_until="domcontentloaded", timeout=35000)
                await asyncio.sleep(2.5)
                await assert_page_clear_of_gates(page)

                matched_btn = None
                for sel in PUBLISHER_PDF_BUTTON_SELECTORS:
                    loc = page.locator(sel).first
                    if await loc.count() > 0 and await loc.is_visible():
                        matched_btn = loc
                        break

                # 若首次打开处于付费墙未露出 PDF 下载按钮，自动唤起本校机构单点登录！
                if matched_btn is None:
                    cfg = load_global_config()
                    activated = await try_activate_institutional_access(
                        page,
                        inst_en=cfg.institution_name_en,
                        inst_zh=cfg.institution_name_zh,
                        idp_entity_id=cfg.institution_idp_entity_id,
                    )
                    if activated:
                        for sel in PUBLISHER_PDF_BUTTON_SELECTORS:
                            loc = page.locator(sel).first
                            if await loc.count() > 0 and await loc.is_visible():
                                matched_btn = loc
                                break

                if matched_btn is None:
                    cfg = load_global_config()
                    raise ScholarBridgeError(
                        ErrorCode.FULLTEXT_UNAVAILABLE,
                        f"该外文文献 (DOI: {doi}) 为付费墙论文，尝试唤起 {cfg.institution_name_zh} ({cfg.institution_name_en}) 机构权限后仍未检测到可用 PDF 下载按钮（可能本校未订购该特定子刊，或尚未登录校园统一身份认证）。",
                        action_hint=(
                            f"请先运行 `campus-auth login --school \"<您的高校>\" --profile {self.profile_name}` 登录高校统一身份认证，使 CARSI/Shibboleth 自动生效后再试。"
                        ),
                    )

                downloaded_pdf = await download_file_via_action(
                    context=context,
                    page=page,
                    trigger_coro=lambda: matched_btn.click(),
                    dest_dir=cache_archive_dir,
                    filename_stem=safe_stem,
                )
            finally:
                await page.close()

        return self._finalize_pdf_result(
            uri=uri,
            paper=paper,
            cached_pdf=downloaded_pdf,
            output_dir=output_dir,
            safe_stem=safe_stem,
            prefer_format=prefer_format,
            notice="已通过校园图书馆机构订阅权限下载外文出版商官方 PDF 并转为结构化 Markdown。",
        )

    def _finalize_pdf_result(
        self,
        uri: str,
        paper: UnifiedPaper,
        cached_pdf: Path,
        output_dir: Path,
        safe_stem: str,
        prefer_format: str,
        notice: str,
    ) -> FulltextResult:
        """统一完成 PDF 归档、配额记账与 Markdown 大纲生成。"""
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
                notice=notice,
            )

        md_text = convert_pdf_to_markdown(cached_pdf, paper=paper)
        cache_archive_dir = get_default_papers_cache_dir()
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
            notice=notice,
        )
