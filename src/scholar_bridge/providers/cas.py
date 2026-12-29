"""中国科学院科技论文预发布平台（ChinaXiv / CAS）数据源插件。

特点：
1. 免校园网、免账号登录，基于 `core.http_client` 纯异步 HTTP 高速检索；
2. 列表页单次请求即可获得完整摘要、作者、提交时间、合作期刊与免费开放获取（OA）PDF 下载地址；
3. 下载官方 PDF 后直接复用 `core.converter.convert_pdf_to_markdown` 转换为带章节大纲的结构化 Markdown。
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil

from bs4 import BeautifulSoup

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

CHINAXIV_BASE_URL = "https://www.chinaxiv.org"


def parse_chinaxiv_search_html(html_content: str) -> list[UnifiedPaper]:
    """纯函数：解析中科院 ChinaXiv 检索结果页 HTML，返回标准 UnifiedPaper 列表。"""
    soup = BeautifulSoup(html_content, "lxml")
    papers: list[UnifiedPaper] = []
    seen_ids: set[str] = set()

    for abs_anchor in soup.select("a[href*='/abs/']"):
        li = abs_anchor.find_parent("li")
        if li is None:
            continue
        href = str(abs_anchor.get("href") or "").strip()
        m_id = re.search(r"/abs/([0-9]{6}\.[0-9]+(?:V\d+)?)", href, re.I)
        if not m_id:
            continue
        native_id = m_id.group(1)
        if native_id in seen_ids:
            continue
        seen_ids.add(native_id)

        # 标题位于 h3 > a
        h3_a = li.select_one("h3 a")
        title = re.sub(r"\s+", " ", h3_a.get_text(" ", strip=True)) if h3_a else ""
        if not title:
            continue

        # 作者列表位于 div.name a
        authors = [
            a.get_text(" ", strip=True)
            for a in li.select("div.name a")
            if a.get_text(" ", strip=True)
        ]

        # 提交日期与合作期刊
        pub_date = ""
        year: int | None = None
        venue = "ChinaXiv (中科院科技论文预发布平台)"
        for span in li.find_all("span"):
            sp_txt = re.sub(r"\s+", " ", span.get_text(" ", strip=True))
            if "提交时间" in sp_txt:
                dm = re.search(r"(20\d{2}-\d{2}-\d{2})", sp_txt)
                if dm:
                    pub_date = dm.group(1)
                    year = int(pub_date[:4])
            elif "合作期刊" in sp_txt:
                j_a = span.find("a")
                if j_a and j_a.get_text(strip=True):
                    coop_j = j_a.get_text(strip=True).strip("《》 ")
                    venue = f"{coop_j} (ChinaXiv预印本)"

        # 摘要提取
        abstract = ""
        for p_tag in li.find_all("p"):
            lbl = p_tag.find("font", class_="label")
            if lbl and "摘要" in lbl.get_text():
                raw_abs = re.sub(r"\s+", " ", p_tag.get_text(" ", strip=True))
                abstract = re.sub(r"^摘要[:：]\s*", "", raw_abs).strip()
                break

        # 下载链接与点击量
        dl_a = li.select_one("a[href*='/user/download.htm']")
        pdf_url = ""
        if dl_a and dl_a.get("href"):
            dl_href = str(dl_a.get("href")).strip()
            pdf_url = f"{CHINAXIV_BASE_URL}{dl_href}" if dl_href.startswith("/") else dl_href
            if "filetype=" not in pdf_url:
                sep = "&" if "?" in pdf_url else "?"
                pdf_url = f"{pdf_url}{sep}filetype=pdf"

        dl_count = 0
        ft_div = li.select_one("div.ft")
        if ft_div:
            nums = re.findall(r"\b(\d+)\b", ft_div.get_text(" ", strip=True))
            if nums:
                dl_count = int(nums[0])

        detail_url = f"{CHINAXIV_BASE_URL}/abs/{native_id}"
        quality_tags = enrich_quality_tags(venue.split(" (")[0], ["中科院ChinaXiv", "OA开放获取"])

        papers.append(
            UnifiedPaper(
                uri=f"cas:{native_id}",
                provider="cas",
                native_id=native_id,
                title=title,
                authors=authors,
                venue=venue,
                year=year,
                publish_date=pub_date,
                doc_type=DocType.PREPRINT,
                abstract=abstract,
                download_count=dl_count,
                quality_tags=quality_tags,
                url=detail_url,
                pdf_download_url=pdf_url,
                has_pdf_fulltext=bool(pdf_url),
            )
        )

    return papers


class CASChinaXivProvider(BaseProvider):
    """中科院学术生态（ChinaXiv 科技论文预印本平台）开放数据源插件。"""

    provider_id = "cas"
    display_name = "中科院 ChinaXiv 科技论文预印本平台 (CAS Open Access)"
    requires_browser_auth = False

    async def check_auth(self) -> AuthStatus:
        """中科院 ChinaXiv 为国家级开放预印本平台，免校园网认证即可检索与下载全文。"""
        return AuthStatus(
            profile=self.profile_name,
            provider=self.provider_id,
            authenticated=True,
            access_mode="open_access_api",
            active_origin=CHINAXIV_BASE_URL,
            entry_url=f"{CHINAXIV_BASE_URL}/home.htm",
            institution_name="公开开放获取 (免校园网登录)",
            browser_running=False,
            message="中科院 ChinaXiv 平台支持免登录直接检索与下载开放获取 PDF 全文。",
        )

    async def search(self, query: SearchQuery) -> SearchResultPage:
        """通过 HTTP 会话检索中科院 ChinaXiv 论文并自动缓存元数据。"""
        await self.rate_limiter.wait_before_request(self.provider_id)

        async with create_async_http_client(timeout_sec=20.0) as client:
            # 先访问首页建立标准会话 Cookie，随后提交检索请求
            await client.get(f"{CHINAXIV_BASE_URL}/home.htm")
            resp = await client.post(
                f"{CHINAXIV_BASE_URL}/user/search.htm",
                data={"keywordbanner": query.query.strip()},
                headers={"Referer": f"{CHINAXIV_BASE_URL}/home.htm"},
            )
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.PROVIDER_ERROR,
                    f"中科院 ChinaXiv 检索接口返回异常状态码：{resp.status_code}。",
                    action_hint="请稍后重试，或切换 `--provider cnki` / `ncpssd`。",
                )
            papers = parse_chinaxiv_search_html(resp.text)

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
            filtered.append(p)

        if query.sort == SortOrder.DATE:
            filtered.sort(key=lambda x: x.publish_date or "", reverse=True)
        elif query.sort == SortOrder.DOWNLOADS:
            filtered.sort(key=lambda x: x.download_count, reverse=True)

        total_found = len(filtered)
        start_idx = (query.page - 1) * query.limit
        limited = filtered[start_idx : start_idx + query.limit]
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
        """获取单篇 ChinaXiv 预印本详情（优先命中缓存，缺失时在线拉取 `/abs/<id>`）。"""
        clean_id = native_id.replace("ChinaXiv:", "").strip()
        uri = f"cas:{clean_id}"
        cached = self.cache_db.get_paper(uri)
        if cached and cached.abstract and not refresh:
            return cached

        await self.rate_limiter.wait_before_request(self.provider_id)
        abs_url = f"{CHINAXIV_BASE_URL}/abs/{clean_id}"
        async with create_async_http_client(timeout_sec=20.0) as client:
            await client.get(f"{CHINAXIV_BASE_URL}/home.htm")
            resp = await client.get(abs_url, headers={"Referer": f"{CHINAXIV_BASE_URL}/home.htm"})
            if resp.status_code != 200:
                raise ScholarBridgeError(
                    ErrorCode.NOT_FOUND,
                    f"未能在 ChinaXiv 找到文献 `{uri}` (HTTP {resp.status_code})。",
                )
            soup = BeautifulSoup(resp.text, "lxml")

        h1 = soup.find("h1")
        title = re.sub(r"\s*(预印本|后印本)\s*$", "", h1.get_text(" ", strip=True)) if h1 else (cached.title if cached else clean_id)
        authors = [a.get_text(strip=True) for a in soup.select("a[href*='field=author']") if a.get_text(strip=True)]
        authors = list(dict.fromkeys(authors)) or (cached.authors if cached else [])

        pdf_a = soup.select_one("a[href*='/user/download.htm'][href*='filetype=pdf'], a[href*='/user/download.htm']")
        pdf_url = ""
        if pdf_a and pdf_a.get("href"):
            hr = str(pdf_a.get("href")).strip()
            pdf_url = f"{CHINAXIV_BASE_URL}{hr}" if hr.startswith("/") else hr

        abstract = cached.abstract if cached else ""
        if not abstract:
            for p_tag in soup.find_all(["p", "div"]):
                txt = re.sub(r"\s+", " ", p_tag.get_text(" ", strip=True))
                if txt.startswith("摘要：") or txt.startswith("摘要:"):
                    abstract = re.sub(r"^摘要[:：]\s*", "", txt)
                    break

        ym = re.match(r"^(20\d{2})\d{2}\.", clean_id)
        year = int(ym.group(1)) if ym else (cached.year if cached else None)

        paper = UnifiedPaper(
            uri=uri,
            provider=self.provider_id,
            native_id=clean_id,
            title=title,
            authors=authors,
            venue=cached.venue if cached else "ChinaXiv (中科院科技论文预发布平台)",
            year=year,
            publish_date=cached.publish_date if cached else "",
            doc_type=DocType.PREPRINT,
            abstract=abstract,
            quality_tags=["中科院ChinaXiv", "OA开放获取"],
            url=abs_url,
            pdf_download_url=pdf_url,
            has_pdf_fulltext=bool(pdf_url),
        )
        self.cache_db.upsert_paper(paper)
        return paper

    async def get_citations(
        self,
        native_id: str,
        direction: str = "both",
        limit: int = 15,
    ) -> CitationNetwork:
        """ChinaXiv 预印本详情页暂不提供在线结构化引文列表，返回空引文图谱结构。"""
        paper = await self.get_detail(native_id, refresh=False)
        return CitationNetwork(source_uri=paper.uri, source_title=paper.title)

    async def fetch_fulltext(
        self,
        native_id: str,
        output_dir: Path,
        prefer_format: str = "md",
        force_refresh: bool = False,
    ) -> FulltextResult:
        """直接通过 HTTP 下载中科院 ChinaXiv 免费开放 PDF 并自动转换为结构化 Markdown。"""
        clean_id = native_id.replace("ChinaXiv:", "").strip()
        uri = f"cas:{clean_id}"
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
                    notice="已直接复用本地缓存的 ChinaXiv 全文 Markdown。",
                )

        self.rate_limiter.check_download_quota(self.provider_id)
        paper = await self.get_detail(clean_id, refresh=False)
        if not paper.pdf_download_url:
            raise ScholarBridgeError(
                ErrorCode.FULLTEXT_UNAVAILABLE,
                f"未能在 ChinaXiv 页面找到文献《{paper.title}》的 PDF 下载地址。",
            )

        await self.rate_limiter.wait_before_request(self.provider_id)
        cache_archive_dir = get_default_papers_cache_dir()
        safe_stem = f"{sanitize_filename(paper.title)}_cas_{clean_id.replace('.', '_')}"
        cached_pdf = cache_archive_dir / f"{safe_stem}.pdf"

        async with create_async_http_client(timeout_sec=45.0) as client:
            await client.get(f"{CHINAXIV_BASE_URL}/home.htm")
            resp = await client.get(paper.pdf_download_url, headers={"Referer": paper.url})
            if resp.status_code != 200 or len(resp.content) < 1024:
                raise ScholarBridgeError(
                    ErrorCode.FULLTEXT_UNAVAILABLE,
                    f"下载 ChinaXiv PDF 失败（HTTP {resp.status_code}）。",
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
                notice="已成功下载中科院 ChinaXiv 开放获取 PDF。",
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
            notice="已下载中科院 ChinaXiv 开放获取 PDF 并自动转换为结构化 Markdown。",
        )
