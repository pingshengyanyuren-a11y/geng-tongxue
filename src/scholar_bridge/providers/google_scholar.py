"""Google Scholar（谷歌学术）持久化浏览器会话驱动插件（`--provider gscholar`）。

核心原则与特性：
1. 快速网络可达性诊断：国内未开启国际学术网络环境时在 3.5 秒内快速反馈并提供免代理直连替代建议，
   避免长时间卡死 Agent；
2. 真实浏览器礼貌访问：复用 `core.browser` 持久化 Chrome 会话驱动，自动提取标题、作者期刊年份行、
   摘要片段、被引次数以及右侧免费 `[PDF]` 全文直链；
3. 严守反爬与验证码合规红线：一旦检测到 Google reCAPTCHA / 异常流量验证页，**立即 0 毫秒停止一切自动化操作**，
   返回 `HUMAN_VERIFICATION_REQUIRED` 状态码交由人类用户处理，绝不尝试点击或绕过任何验证码。
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
from urllib.parse import quote

from bs4 import BeautifulSoup
import httpx

from scholar_bridge.core.auth import get_provider_auth_status
from scholar_bridge.core.browser import assert_page_clear_of_gates, connect_profile_browser
from scholar_bridge.core.config import get_default_papers_cache_dir, load_global_config
from scholar_bridge.core.converter import (
    convert_pdf_to_markdown,
    extract_markdown_outline,
    sanitize_filename,
)
from scholar_bridge.core.http_client import DEFAULT_HEADERS, create_async_http_client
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

GSCHOLAR_BASE_URL = "https://scholar.google.com"


def parse_google_scholar_html(html_content: str) -> tuple[list[UnifiedPaper], int]:
    """纯函数：解析 Google Scholar 检索结果页 HTML，返回 (UnifiedPaper 列表, 估算命中总数)。"""
    soup = BeautifulSoup(html_content, "lxml")

    total_found = 0
    ab_md = soup.select_one("#gs_ab_md .gs_ab_mdw")
    if ab_md:
        txt = ab_md.get_text(" ", strip=True)
        m_cnt = re.search(r"(?:找到约|About)\s*([0-9,，]+)\s*(?:条结果|results)", txt, re.I)
        if m_cnt:
            total_found = int(re.sub(r"[^\d]", "", m_cnt.group(1)))

    papers: list[UnifiedPaper] = []
    for block in soup.select("div.gs_r.gs_or.gs_scl, div.gs_ri"):
        # 若匹配到外层 div.gs_r，定位内部的 .gs_ri；避免内外层重复解析
        if "gs_ri" in (block.get("class") or []) and block.find_parent("div", class_="gs_or") is not None:
            continue

        cid = str(block.get("data-cid") or "").strip()
        ri = block.select_one(".gs_ri") if "gs_ri" not in (block.get("class") or []) else block
        if ri is None:
            continue

        rt = ri.select_one("h3.gs_rt")
        if rt is None:
            continue

        # 剥离 [HTML] / [PDF] / [图书] 等前缀标签
        for ctc in rt.select(".gs_ctc, .gs_ctu"):
            ctc.extract()

        title_link = rt.find("a")
        title = re.sub(r"\s+", " ", (title_link or rt).get_text(" ", strip=True)).strip()
        if not title:
            continue
        landing_url = str(title_link.get("href") or "").strip() if title_link else ""

        if not cid:
            cid = f"gs_{abs(hash(title + landing_url)) % 100000000}"

        # 解析作者、期刊来源与发表年份行（格式如：G Nearing, D Cohen... - Nature, 2024 - nature.com）
        meta_div = ri.select_one("div.gs_a")
        authors: list[str] = []
        venue = ""
        year: int | None = None
        if meta_div:
            meta_txt = re.sub(r"\s+", " ", meta_div.get_text(" ", strip=True)).replace("\xa0", " ")
            parts = [p.strip() for p in meta_txt.split(" - ")]
            if parts:
                authors = [a.strip().rstrip("….") for a in parts[0].split(",") if a.strip().rstrip("….")]
            if len(parts) >= 2:
                ym = re.search(r"\b(19\d{2}|20\d{2})\b", parts[1])
                if ym:
                    year = int(ym.group(1))
                    venue_part = parts[1][: ym.start()].strip(" ,，-")
                    venue = venue_part
                else:
                    venue = parts[1]

        # 摘要片段
        rs_div = ri.select_one("div.gs_rs")
        abstract = re.sub(r"\s+", " ", rs_div.get_text(" ", strip=True)).strip() if rs_div else ""

        # 被引次数（支持中英文界面：'被引用次数：733' 或 'Cited by 733'）
        cited_count = 0
        for fl_a in ri.select(".gs_fl a"):
            fl_txt = fl_a.get_text(" ", strip=True)
            cm = re.search(r"(?:被引用次数[:：]\s*|Cited by\s+)(\d+)", fl_txt, re.I)
            if cm:
                cited_count = int(cm.group(1))
                break

        # 右侧免费 [PDF] 全文直链（div.gs_or_ggsm a）
        pdf_url = ""
        ggsm_a = block.select_one("div.gs_or_ggsm a[href]")
        if ggsm_a:
            gg_txt = ggsm_a.get_text(" ", strip=True).upper()
            hr = str(ggsm_a.get("href") or "").strip()
            if "[PDF]" in gg_txt or hr.lower().endswith(".pdf") or "arxiv.org/pdf/" in hr.lower():
                pdf_url = hr

        # 尝试从落地链接提取 DOI
        doi = ""
        m_doi = re.search(r"(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", landing_url)
        if m_doi:
            doi = m_doi.group(1).rstrip(".")

        raw_badges = ["GoogleScholar"]
        if pdf_url:
            raw_badges.append("OA免费PDF")
        if cited_count >= 100:
            raw_badges.append("高被引论文")
        quality_tags = enrich_quality_tags(venue, raw_badges)

        papers.append(
            UnifiedPaper(
                uri=f"gscholar:{cid}",
                provider="gscholar",
                native_id=cid,
                title=title,
                authors=authors,
                venue=venue,
                year=year,
                doc_type=DocType.JOURNAL,
                doi=doi,
                abstract=abstract,
                cited_count=cited_count,
                quality_tags=quality_tags,
                url=landing_url,
                pdf_download_url=pdf_url,
                has_pdf_fulltext=bool(pdf_url),
            )
        )

    if total_found == 0 and papers:
        total_found = len(papers)
    return papers, total_found


class GoogleScholarProvider(BaseProvider):
    """Google Scholar（谷歌学术）持久化浏览器会话插件。"""

    provider_id = "gscholar"
    display_name = "Google Scholar (谷歌学术 - 浏览器礼貌检索 & 右侧免费 PDF 直提)"
    requires_browser_auth = True

    async def _check_network_reachable(self) -> bool:
        """在 3.5 秒内快速检查当前网络（或用户配置的代理）能否访问 scholar.google.com。"""
        cfg = load_global_config()
        client_kwargs = {"timeout": httpx.Timeout(3.5), "headers": DEFAULT_HEADERS, "follow_redirects": True}
        if cfg.http_proxy:
            client_kwargs["proxy"] = cfg.http_proxy
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.head(f"{GSCHOLAR_BASE_URL}/", timeout=3.5)
                return resp.status_code < 500
        except Exception:
            return False

    async def check_auth(self) -> AuthStatus:
        reachable = await self._check_network_reachable()
        status = await get_provider_auth_status(profile_name=self.profile_name, provider=self.provider_id)
        if not reachable:
            status.authenticated = False
            status.message = (
                "当前网络环境无法直连 scholar.google.com（连接超时）。"
                "如需使用谷歌学术请确保国际学术网络/系统代理已开启，或直接使用免代理直连的 `--provider openalex` / `nature` / `arxiv`。"
            )
        return status

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """通过持久化浏览器会话在 Google Scholar 礼貌检索论文列表。"""
        if not await self._check_network_reachable():
            raise ScholarBridgeError(
                ErrorCode.PROVIDER_ERROR,
                "当前网络环境无法连接 Google Scholar (https://scholar.google.com 连接超时)。",
                action_hint=(
                    "请开启国际学术网络环境（或在 ~/.scholar-bridge/config.json 配置 http_proxy），"
                    "也可立即改用免代理直连全球 2.5 亿文献的 `--provider openalex`、`nature` 或 `arxiv`。"
                ),
            )

        await self.rate_limiter.wait_before_request(self.provider_id)

        start_offset = (query.page - 1) * 10
        params = ["hl=zh-CN", f"q={quote(query.query.strip())}", f"start={start_offset}"]
        if query.year_start:
            params.append(f"as_ylo={query.year_start}")
        if query.year_end:
            params.append(f"as_yhi={query.year_end}")
        if query.sort == SortOrder.DATE:
            params.append("scisbd=1")
        search_url = f"{GSCHOLAR_BASE_URL}/scholar?{'&'.join(params)}"

        async with connect_profile_browser(
            profile_name=self.profile_name,
            auto_launch=True,
            start_url=search_url,
        ) as (_, context, _):
            page = await context.new_page()
            try:
                await page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
                # 严守合规红线：一旦出现 Google reCAPTCHA 验证页，立即安全暂停并通知用户，绝不绕过！
                await assert_page_clear_of_gates(page)

                # 检查是否存在 #gs_captcha_c 隐藏或内嵌人机挑战容器
                has_gs_captcha = await page.evaluate(
                    "() => Boolean(document.querySelector('#gs_captcha_c, #recaptcha, iframe[src*=\"recaptcha\"]'))"
                )
                if has_gs_captcha:
                    raise ScholarBridgeError(
                        ErrorCode.HUMAN_VERIFICATION_REQUIRED,
                        "Google Scholar 弹出了人机安全验证提示，CLI 已立即暂停一切自动化操作。",
                        action_hint="请在已打开的浏览器窗口查看并手动确认，或直接使用零验证码的开放 API 源 `--provider openalex`。",
                    )

                html = await page.content()
                papers, total_found = parse_google_scholar_html(html)
            finally:
                await page.close()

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
        """读取已缓存的 Google Scholar 条目（若含 DOI 则自动通过 OpenAlex/Crossref 补全完整摘要与卷期页码！）。"""
        uri = f"gscholar:{native_id}"
        cached = self.cache_db.get_paper(uri)
        if cached is None:
            raise ScholarBridgeError(
                ErrorCode.NOT_FOUND,
                f"本地缓存中未找到 Google Scholar 条目 `{uri}`。",
                action_hint="请先运行 `acad search <关键词> --provider gscholar`。",
            )
        if cached.doi and (len(cached.abstract) < 220 or not cached.pages or refresh):
            try:
                from scholar_bridge.providers.doi_resolver import InstitutionalDOIProvider

                doi_prov = InstitutionalDOIProvider(profile_name=self.profile_name, cache_db=self.cache_db)
                enriched = await doi_prov.get_detail(cached.doi, refresh=refresh)
                merged = enriched.model_copy(
                    update={
                        "uri": uri,
                        "provider": "gscholar",
                        "native_id": native_id,
                        "pdf_download_url": cached.pdf_download_url or enriched.pdf_download_url,
                        "has_pdf_fulltext": bool(cached.pdf_download_url or enriched.pdf_download_url),
                    }
                )
                self.cache_db.upsert_paper(merged)
                return merged
            except Exception:
                pass
        return cached

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """若条目包含 DOI 则自动通过 OpenAlex 图谱零验证码提取双向引文。"""
        paper = await self.get_detail(native_id, refresh=False)
        if paper.doi:
            from scholar_bridge.providers.doi_resolver import InstitutionalDOIProvider

            doi_prov = InstitutionalDOIProvider(profile_name=self.profile_name, cache_db=self.cache_db)
            net = await doi_prov.get_citations(paper.doi, direction=direction, limit=limit)
            return net.model_copy(update={"source_uri": paper.uri})
        return CitationNetwork(source_uri=paper.uri, source_title=paper.title)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """优先下载 Google Scholar 右侧检出的免费 `[PDF]` 直链；无直链时按 DOI 走校园机构订阅通道。"""
        paper = await self.get_detail(native_id, refresh=False)
        output_dir = output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        if paper.pdf_download_url:
            self.rate_limiter.check_download_quota(self.provider_id)
            cache_archive_dir = get_default_papers_cache_dir()
            safe_stem = f"{sanitize_filename(paper.title)}_gs_{native_id}"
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
                            notice="已通过 Google Scholar 右侧免费 PDF 直链下载并转为结构化 Markdown。",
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
            return await doi_prov.fetch_fulltext(paper.doi, output_dir, prefer_format, force_refresh)

        raise ScholarBridgeError(
            ErrorCode.FULLTEXT_UNAVAILABLE,
            f"Google Scholar 条目《{paper.title}》未提供免费 [PDF] 直链且未解析出 DOI。",
        )
